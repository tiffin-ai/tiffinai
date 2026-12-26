"""Locating the project and its Tiffin AI folders, plus small git helpers."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .profiling import count, step

CONTEXT_DIR = ".context"
CACHE_DIR = ".tiffinai"
CORE_FILE = "core.md"
CONTEXT_HEADER = "Context from Tiffin AI:"  # what the hooks send starts with this
MAP_HEADER = "Files most likely to matter for this task"  # and finding this in it means that there was a map


# On Windows a program is looked for in the current folder before the PATH, and that folder is somebody's project: a
# git.exe in it would run instead of Git. With this variable Windows and Python look on the PATH only.
_PATH_ONLY = "NoDefaultCurrentDirectoryInExePath"
_OURS = "tiffinai"  # its value when it was set here or by our editor extension, not by you


class NoGit(FileNotFoundError):
    """Git is not on the PATH."""

    def __init__(self) -> None:
        super().__init__("Git was not found on the PATH. Tiffin AI needs it to see what changed: install it from https://git-scm.com")


def trust_only_the_path() -> None:
    """Never start a program that merely lies in the current folder. Holds for this process and all it starts."""
    if os.name == "nt":
        os.environ.setdefault(_PATH_ONLY, _OURS)


def your_environment() -> dict[str, str]:
    """The environment as it was before ``trust_only_the_path``."""
    return {k: v for k, v in os.environ.items() if not (k.lower() == _PATH_ONLY.lower() and v == _OURS)}


def program(name: str) -> str | None:
    """Where a program is on the PATH. Before 3.12, Python also finds one in the current folder: that is not it."""
    import shutil

    found = shutil.which(name)
    return found if found and os.path.isabs(found) else None


def run_git(root: Path, *args: str, check: bool = False) -> str:
    """Run a git command in ``root`` and return stdout ('' if git fails and check is False)."""
    count("git")
    with step("git"):
        proc = _git_text(root, args)
    if proc.returncode != 0:
        if check:
            raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
        return ""
    return proc.stdout


def _git_text(root: Path, args: tuple[str, ...]):
    import subprocess  # loaded only when git runs: most hooks never start it

    try:
        return subprocess.run(
            ["git", *args],
            cwd=root,
            stdin=subprocess.DEVNULL,  # never the MCP server's stdin: on Windows, inheriting it can hang the call
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError:
        if not root.is_dir():
            raise
        raise NoGit from None


def git_bytes(root: Path, *args: str, check: bool = False, send: bytes = b"") -> bytes:
    """``run_git`` for output that must arrive exactly as git wrote it, such as the lines of a file."""
    import subprocess

    count("git")
    with step("git"):
        try:
            proc = subprocess.run(["git", *args], cwd=root, input=send, capture_output=True)
        except FileNotFoundError:
            if not root.is_dir():
                raise
            raise NoGit from None
    if proc.returncode != 0:
        if check:
            raise RuntimeError(f"git {' '.join(args[:6])} failed: {proc.stderr.decode('utf-8', 'replace').strip()}")
        return b""
    return proc.stdout


def files_at(root: Path, rev: str, folder: str, *, include_links: bool = False) -> dict[str, bytes | None]:
    """Every file in ``folder`` as it was at ``rev``. Included links have no contents."""
    listed = []
    out: dict[str, bytes | None] = {}
    for entry in git_bytes(root, "ls-tree", "-r", "-z", rev, "--", folder).split(b"\0"):
        meta, _, name = entry.partition(b"\t")
        mode, _, rest = meta.partition(b" ")
        if name and mode in (b"100644", b"100755") and name.startswith(f"{folder}/".encode()):
            listed.append((name.decode("utf-8", "replace"), rest.split()[1]))
        elif name and include_links:
            out[name.decode("utf-8", "replace")] = None
    data = git_bytes(root, "cat-file", "--batch", send=b"".join(sha + b"\n" for _, sha in listed)) if listed else b""
    at = 0
    for name, _sha in listed:
        end = data.index(b"\n", at)
        size = int(data[at:end].split()[2])
        out[name] = data[end + 1 : end + 1 + size]
        at = end + 1 + size + 1
    return out


def _has_git(folder: Path) -> bool:
    git = folder / ".git"
    return git.is_file() or (git / "HEAD").is_file()  # a file in a worktree or submodule


def _set_up(folder: Path) -> bool:
    """Whether ``folder`` is the top of a git checkout that Tiffin AI has indexed. Git agreed to that
    when it was indexed, so there is no need to ask again: each question is a process, which adds up
    in the hooks. Anywhere else git must be asked, as it refuses folders it doesn't trust."""
    return "GIT_DIR" not in os.environ and (folder / CACHE_DIR / "index.db").is_file() and _has_git(folder)


@dataclass(frozen=True)
class Project:
    root: Path

    @classmethod
    def find(cls, start: Path | str | None = None) -> "Project":
        """Use the git top-level folder if there is one, else the start folder."""
        start_path = Path(start or Path.cwd()).resolve()
        nearest = next((folder for folder in (start_path, *start_path.parents) if _has_git(folder)), None)
        if nearest and _set_up(nearest):
            return cls(nearest)
        if nearest in (start_path, None) and not ({"GIT_DIR", "GIT_WORK_TREE"} & os.environ.keys()):
            # The top of a checkout, or no checkout at all: git's answer is known without starting it.
            return cls(start_path)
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
    def has_rule_inputs(self) -> bool:
        return self.db_path.exists() or self.context_dir.exists() or self.context_dir.is_symlink()

    @property
    def is_git(self) -> bool:
        return _set_up(self.root) or bool(run_git(self.root, "rev-parse", "--git-dir").strip())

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
        out = run_git(self.root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")  # -z: names as they are
        return sorted({name for name in out.split("\0") if name})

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
