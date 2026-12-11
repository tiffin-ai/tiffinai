"""`tiffinai init`: starter files for a project."""

from __future__ import annotations

from pathlib import Path

from .project import CACHE_DIR, Project

CORE_TEMPLATE = """\
# Project core
<!-- Always sent to the agent. Keep it under ~300 tokens: stack, how to run tests, top rules. -->

- Stack: (fill in, e.g. Python 3.12 + FastAPI + PostgreSQL)
- Run tests: (fill in, e.g. `pytest -q`)
- Keep changes small and focused; run the tests before you finish.
"""

EXAMPLE_RULE = """\
---
id: example-small-functions
description: Keep functions small and named for what they do
type: rule
priority: should
tags: [style, readability]
why: Small, well-named functions are easier for people and agents to change safely.
---
Prefer functions under ~40 lines. Name them for what they do, not how.
"""

EXAMPLE_ENFORCED = """\
---
id: example-no-breakpoints
description: No leftover debugger calls
type: rule
priority: must
paths: ["**/*.py"]
enforce:
  kind: grep
  pattern: "\\\\bbreakpoint\\\\(\\\\)|\\\\bpdb\\\\.set_trace\\\\("
  message: Remove debugger calls before finishing.
---
Never leave breakpoint() or pdb.set_trace() in code.
"""


def _write_if_missing(path: Path, text: str, created: list[Path]) -> None:
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        created.append(path)


def ensure_gitignore(project: Project) -> bool:
    path = project.root / ".gitignore"
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    if any(line.strip().rstrip("/") == CACHE_DIR for line in existing.splitlines()):
        return False
    text = existing.rstrip("\n") + ("\n\n" if existing.strip() else "") + f"# Tiffin AI local index\n{CACHE_DIR}/\n"
    path.write_text(text, encoding="utf-8")
    return True


def add_codeowner(project: Project, owner: str) -> bool:
    path = project.root / ".github" / "CODEOWNERS"
    line = f"/.context/ {owner}"
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    if line in existing:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(existing.rstrip("\n") + ("\n" if existing.strip() else "") + line + "\n", encoding="utf-8")
    return True


def init_project(project: Project, codeowner: str | None = None) -> list[str]:
    created: list[Path] = []
    _write_if_missing(project.core_file, CORE_TEMPLATE, created)
    # Examples of the format. The leading _ keeps them from loading: copy one to a name without it.
    _write_if_missing(project.context_dir / "rules" / "_example-small-functions.md", EXAMPLE_RULE, created)
    _write_if_missing(project.context_dir / "rules" / "_example-no-breakpoints.md", EXAMPLE_ENFORCED, created)
    notes = [f"created {p.relative_to(project.root).as_posix()}" for p in created]
    if ensure_gitignore(project):
        notes.append(f"added {CACHE_DIR}/ to .gitignore")
    if codeowner and add_codeowner(project, codeowner):
        notes.append(f"added /.context/ {codeowner} to .github/CODEOWNERS")
    return notes
