"""Locating the project and its Tiffin AI folders, plus small git helpers."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

CONTEXT_DIR = ".context"
CACHE_DIR = ".tiffinai"
CORE_FILE = "core.md"


def run_git(root: Path, *args: str, check: bool = False) -> str:
    """Run a git command in ``root`` and return stdout ('' if git fails and check is False)."""
    proc = subprocess.run(
        ["git", *args],
        cwd=root,
        stdin=subprocess.DEVNULL,  # never the MCP server's stdin: on Windows, inheriting it can hang the call
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        if check:
            raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
        return ""
    return proc.stdout


@dataclass(frozen=True)
class Project:
    root: Path

    @classmethod
    def find(cls, start: Path | str | None = None) -> "Project":
        """Use the git top-level folder if there is one, else the start folder."""
        start_path = Path(start or Path.cwd()).resolve()
        top = run_git(start_path, "rev-parse", "--show-toplevel").strip()
        return cls(Path(top).resolve() if top else start_path)

    @property
    def context_dir(self) -> Path:
        return self.root / CONTEXT_DIR

    @property
    def cache_dir(self) -> Path:
        return self.root / CACHE_DIR

    @property
    def core_file(self) -> Path:
        return self.context_dir / CORE_FILE

    @property
    def db_path(self) -> Path:
        return self.cache_dir / "index.db"

    @property
    def is_git(self) -> bool:
        return bool(run_git(self.root, "rev-parse", "--git-dir").strip())

    def core_text(self) -> str:
        return self.core_file.read_text(encoding="utf-8") if self.core_file.exists() else ""

    def tracked_files(self) -> list[str]:
        """Files git tracks plus untracked files that aren't ignored, as POSIX paths."""
        if not self.is_git:
            return sorted(
                p.relative_to(self.root).as_posix()
                for p in self.root.rglob("*")
                if p.is_file() and CACHE_DIR not in p.parts and ".git" not in p.parts
            )
        out = run_git(self.root, "ls-files", "--cached", "--others", "--exclude-standard")
        return sorted({line.strip() for line in out.splitlines() if line.strip()})

    def changed_files(self) -> list[str]:
        """Files changed against HEAD, plus new untracked files."""
        if not self.is_git:
            return []
        changed = run_git(self.root, "diff", "--name-only", "HEAD")
        if not changed:  # repo with no commits yet
            changed = run_git(self.root, "diff", "--name-only", "--cached")
        untracked = run_git(self.root, "ls-files", "--others", "--exclude-standard")
        files = {line.strip() for line in (changed + "\n" + untracked).splitlines() if line.strip()}
        return sorted(f for f in files if (self.root / f).exists())

    def rel(self, path: str | Path) -> str:
        """Turn an absolute or relative path into a project-relative POSIX path."""
        p = Path(path)
        if p.is_absolute():
            try:
                p = p.resolve().relative_to(self.root)
            except ValueError:
                return p.as_posix()
        return p.as_posix()
