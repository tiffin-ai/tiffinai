"""Rules as code: run each rule's `enforce` check on changed files."""

from __future__ import annotations

import re
import shlex
import subprocess
from dataclasses import dataclass

from .chunk import Chunk
from .project import Project
from .text import any_glob

MAX_HITS_PER_FILE = 5


@dataclass
class Violation:
    rule_id: str
    message: str
    file: str | None = None
    line: int | None = None

    def __str__(self) -> str:
        where = ""
        if self.file:
            where = f"{self.file}:{self.line}: " if self.line else f"{self.file}: "
        return f"{where}[{self.rule_id}] {self.message}"


def _targets(chunk: Chunk, files: list[str]) -> list[str]:
    return [f for f in files if not chunk.paths or any_glob(f, chunk.paths)]


def _grep(project: Project, chunk: Chunk, files: list[str]) -> list[Violation]:
    enforce = chunk.enforce or {}
    pattern = re.compile(enforce["pattern"])
    message = enforce.get("message") or chunk.description or "matches a forbidden pattern"
    out: list[Violation] = []
    for f in files:
        path = project.root / f
        if not path.is_file():
            continue
        try:
            lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue
        hits = 0
        for n, line in enumerate(lines, 1):
            if pattern.search(line):
                out.append(Violation(chunk.id, message, f, n))
                hits += 1
                if hits >= MAX_HITS_PER_FILE:
                    break
    return out


def _command(project: Project, chunk: Chunk, files: list[str], timeout: int) -> list[Violation]:
    enforce = chunk.enforce or {}
    cmd = str(enforce["cmd"])
    if "{files}" in cmd:
        cmd = cmd.replace("{files}", " ".join(shlex.quote(f) for f in files))
    message = enforce.get("message") or chunk.description or f"`{enforce['cmd']}` failed"
    try:
        proc = subprocess.run(
            cmd, shell=True, cwd=project.root, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return [Violation(chunk.id, f"`{cmd}` timed out after {timeout}s")]
    if proc.returncode == 0:
        return []
    tail = "\n".join((proc.stdout + proc.stderr).strip().splitlines()[-15:])
    return [Violation(chunk.id, f"{message}\n{tail}".strip())]


def run_checks(
    project: Project, chunks: list[Chunk], files: list[str] | None = None, timeout: int = 120
) -> list[Violation]:
    files = [project.rel(f) for f in files] if files is not None else project.changed_files()
    violations: list[Violation] = []
    for chunk in sorted((c for c in chunks if c.enforced), key=lambda c: c.id):
        targets = _targets(chunk, files)
        if not targets:
            continue
        kind = (chunk.enforce or {}).get("kind")
        if kind == "grep":
            violations += _grep(project, chunk, targets)
        elif kind in ("lint", "script"):
            violations += _command(project, chunk, targets, timeout)
    return violations
