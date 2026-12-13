"""Which of a project's commands you have allowed on this computer.

A `lint` or `script` rule runs a command that comes with the project, so in a repository you don't know
it is someone else's command. None runs before you have seen it and said yes. A yes is for that exact
command and the project files it names: change either, and you are asked again. It is kept in your home
folder, where the project can't reach it: a repository can never approve its own commands.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import unicodedata
from pathlib import Path

from .chunk import Chunk
from .project import CACHE_DIR, Project

# What these really run is written in a file of the project. Of some, only the part with the commands counts.
RUNNERS = {
    "npm": ("package.json",), "npx": ("package.json",), "pnpm": ("package.json",), "yarn": ("package.json",), "bun": ("package.json",),
    "composer": ("composer.json",), "make": ("Makefile", "makefile", "GNUmakefile"), "just": ("justfile", "Justfile"),
    "task": ("Taskfile.yml", "Taskfile.yaml"), "rake": ("Rakefile",), "tox": ("tox.ini", "pyproject.toml"), "nox": ("noxfile.py",),
    "pre-commit": (".pre-commit-config.yaml",), "inv": ("tasks.py",), "invoke": ("tasks.py",),
}
SCRIPTS_ONLY = ("package.json", "composer.json")


def named_files(project: Project, chunk: Chunk) -> list[str]:
    """The project files a rule's command names, or that say what it runs."""
    found: dict[str, None] = {}
    for word in re.split(r"[\s;&|()<>\"'=`]+", chunk.command.replace("\\", "/")):
        name = word.removeprefix("./")
        candidates = (*RUNNERS.get(Path(name).name.removesuffix(".exe"), ()), name)
        for rel in candidates:
            path = project.root / rel
            try:
                inside = rel and path.is_file() and path.resolve().is_relative_to(project.root.resolve())
            except (OSError, ValueError):
                continue
            if inside:
                found[rel] = None
    return list(found)


def fingerprint(project: Project, chunk: Chunk) -> str:
    """Changes with the command, and with the files that decide what it does."""
    parts = [chunk.id, chunk.command]
    for rel in named_files(project, chunk):
        data = (project.root / rel).read_bytes()
        if rel in SCRIPTS_ONLY:
            try:
                data = json.dumps(json.loads(data).get("scripts"), sort_keys=True).encode()
            except (ValueError, AttributeError):
                pass  # not what it should be: any change to it counts
        parts += [rel, hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()]
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


class Approvals:
    """The yeses given on this computer, by project folder."""

    def __init__(self, project: Project, home: Path | None = None):
        self.project = project
        self.path = (home or Path.home()) / CACHE_DIR / "approvals.json"
        self.key = str(project.root)

    def _read(self) -> dict[str, dict[str, str]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return {k: v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}

    def _write(self, data: dict[str, dict[str, str]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        part = self.path.with_name(f"{self.path.name}.{os.getpid()}")
        part.write_text(json.dumps(data, indent=2), encoding="utf-8")
        part.replace(self.path)

    def allows(self, chunk: Chunk) -> bool:
        return fingerprint(self.project, chunk) in self._read().get(self.key, {})

    def changed(self, chunk: Chunk) -> bool:
        """Whether you allowed this rule's command before, but it is no longer the same."""
        return not self.allows(chunk) and chunk.id in self._read().get(self.key, {}).values()

    def approve(self, chunks: list[Chunk]) -> None:
        data = self._read()
        ids = {c.id for c in chunks}
        kept = {print_: rule for print_, rule in data.get(self.key, {}).items() if rule not in ids}
        data[self.key] = {**kept, **{fingerprint(self.project, c): c.id for c in chunks}}
        self._write(data)

    def forget(self) -> int:
        """Take back every yes for this project."""
        data = self._read()
        n = len(data.pop(self.key, {}))
        if n:
            self._write(data)
        return n


def visible(text: str) -> str:
    """Text from a project, with whatever a terminal would act on or hide written out: what you approve
    has to be what you see."""
    return "".join(
        c if c in "\n\t" or not unicodedata.category(c).startswith("C") else f"\\u{ord(c):04x}" for c in text
    )
