"""What `tiffinai init` adds to a project, shown before it does (`init --dry-run`), and taken out again
(`tiffinai uninstall`).

The preview runs the same code as `init`, on copies of the files it may touch in a temporary folder, so it
can't say something different from what `init` would do. Removal takes out only what is exactly Tiffin AI's:
its hook commands, and its MCP server entries as `init` wrote them. Anything else in those files, and the
rules in .context/, stay.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import install
from .project import CACHE_DIR, CONTEXT_DIR, Project
from .scaffold import init_project
from .settings import configure_auto_import, project_file

FILES = (
    ".gitignore", ".github/CODEOWNERS", f"{CONTEXT_DIR}/core.md", f"{CONTEXT_DIR}/rules/_example-small-functions.md",
    f"{CONTEXT_DIR}/rules/_example-no-breakpoints.md", ".claude/settings.json", ".mcp.json", ".codex/config.toml",
    ".codex/hooks.json",
)
OUR_COMMANDS = (
    install.PROMPT_COMMAND, install.POST_EDIT_COMMAND, install.HELPER_COMMAND, install.STOP_COMMAND,
    install.CODEX_PROMPT_COMMAND, install.CODEX_STOP_COMMAND,
)
OUR_SERVER = {"command": "tiffinai", "args": ["serve"]}
GITIGNORE_BLOCK = f"# Tiffin AI local index\n{CACHE_DIR}/\n"
ADDS = "adds to it; what is there stays"
# What a new file is for, where the command line only gives its name.
PURPOSE = {
    ".gitignore": f"keeps the local index in {CACHE_DIR}/ out of git",
    ".github/CODEOWNERS": f"asks that person or team to review changes to {CONTEXT_DIR}/",
    f"{CONTEXT_DIR}/core.md": "a template for what every agent should know; not sent before you fill it in",
    f"{CONTEXT_DIR}/rules/_example-small-functions.md": "an example of guidance; not in use, as its name starts with _",
    f"{CONTEXT_DIR}/rules/_example-no-breakpoints.md": "an example of a check; not in use, as its name starts with _",
    f"{CONTEXT_DIR}/settings.json": "this project's Tiffin AI settings, such as reading your instruction files again when they change",
}


@dataclass(frozen=True)
class Planned:
    """One file `init` would write."""

    action: str  # create or change
    path: str
    why: str = ""  # as the command line says it; "" where the file's name is enough there

    @property
    def line(self) -> str:
        return f"{self.action} {self.path}" + (f": {self.why}" if self.why else "")

    @property
    def purpose(self) -> str:
        """Why, for a page with room to say it for every file."""
        return self.why or PURPOSE.get(self.path, "")


def preview_init(
    project: Project, hooks: bool, mcp: bool, codex: bool, auto_import: bool | None, codeowner: str | None,
) -> list[str]:
    """What `init` with these options would create or change, as "create X" and "change X: why" lines."""
    return [p.line for p in planned_init(project, hooks, mcp, codex, auto_import, codeowner)]


def planned_init(
    project: Project, hooks: bool, mcp: bool, codex: bool, auto_import: bool | None, codeowner: str | None,
) -> list[Planned]:
    """The files `init` with these options would create or change, and why."""
    names = [*FILES, project_file(project).relative_to(project.root).as_posix()]
    mirror = Path(tempfile.mkdtemp(prefix="tiffinai-preview-")).resolve()
    try:
        for rel in names:
            if (project.root / rel).is_file():
                (mirror / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(project.root / rel, mirror / rel)
        copy = Project(mirror)
        init_project(copy, codeowner)
        configure_auto_import(copy, auto_import)
        why = {}
        if hooks and install.install_claude_hooks(copy):
            why[".claude/settings.json"] = "Claude Code hooks"
        if mcp and install.install_mcp_config(copy):
            why[".mcp.json"] = "the tiffinai MCP server"
        if codex and mcp and install.install_codex_mcp(copy):
            why[".codex/config.toml"] = "the tiffinai MCP server, appended"
        if codex and hooks and install.install_codex_hooks(copy):
            why[".codex/hooks.json"] = "Codex hooks"
        planned = []
        for rel in names:
            before, after = project.root / rel, mirror / rel
            if not after.is_file():
                continue
            if not before.is_file():
                planned.append(Planned("create", rel, why.get(rel, "")))
            elif before.read_bytes() != after.read_bytes():
                planned.append(Planned("change", rel, why.get(rel, ADDS)))
        return planned
    finally:
        shutil.rmtree(mirror, ignore_errors=True)


@dataclass
class Removal:
    writes: dict[str, bytes | None] = field(default_factory=dict)  # new contents, or None to delete the file
    done: list[str] = field(default_factory=list)  # what is taken out, for people
    kept: list[str] = field(default_factory=list)  # what stays, and why
    remove_index: bool = False


def _drop_hooks(data: dict) -> int:
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return 0
    removed = 0
    for event in list(hooks):
        entries = hooks[event]
        if not isinstance(entries, list):
            continue
        kept_entries = []
        for entry in entries:
            inner = entry.get("hooks") if isinstance(entry, dict) else None
            if not isinstance(inner, list):
                kept_entries.append(entry)
                continue
            ours = [h for h in inner if isinstance(h, dict) and h.get("command") in OUR_COMMANDS]
            removed += len(ours)
            rest = [h for h in inner if h not in ours]
            if rest:
                kept_entries.append({**entry, "hooks": rest})
            elif not ours:
                kept_entries.append(entry)
        if kept_entries:
            hooks[event] = kept_entries
        else:
            del hooks[event]
    if not hooks:
        del data["hooks"]
    return removed


def _json(project: Project, rel: str, plan: Removal, change) -> None:
    path = project.root / rel
    if not path.is_file():
        return
    try:
        data: Any = json.loads(path.read_text(encoding="utf-8") or "{}")
    except (OSError, ValueError) as error:
        plan.kept.append(f"{rel}: can't be read ({error}); look at it yourself")
        return
    if not isinstance(data, dict):
        plan.kept.append(f"{rel}: not a JSON object; left as it is")
        return
    if said := change(data):
        plan.writes[rel] = None if not data else (json.dumps(data, indent=2) + "\n").encode("utf-8")
        plan.done.append(f"{rel}: {said}" + ("; the file is now empty, so it is deleted" if not data else ""))


def plan_removal(project: Project, index: bool = False) -> Removal:
    plan = Removal(remove_index=index)

    def hooks(data: dict) -> str:
        n = _drop_hooks(data)
        return f"took out {n} Tiffin AI hook{'s' if n != 1 else ''}" if n else ""

    def server(data: dict) -> str:
        servers = data.get("mcpServers")
        if not isinstance(servers, dict) or "tiffinai" not in servers:
            return ""
        if servers["tiffinai"] != OUR_SERVER:
            plan.kept.append(".mcp.json: the tiffinai server was changed by hand; left as it is")
            return ""
        del servers["tiffinai"]
        if not servers:
            del data["mcpServers"]
        return "took out the tiffinai MCP server"

    _json(project, ".claude/settings.json", plan, hooks)
    _json(project, ".codex/hooks.json", plan, hooks)
    _json(project, ".mcp.json", plan, server)

    toml = project.root / ".codex" / "config.toml"
    if toml.is_file():
        text = toml.read_bytes().decode("utf-8-sig")
        if install.CODEX_MCP in text:
            rest = text.replace("\n" + install.CODEX_MCP, "", 1) if "\n" + install.CODEX_MCP in text else text.replace(install.CODEX_MCP, "", 1)
            plan.writes[".codex/config.toml"] = rest.encode("utf-8") if rest.strip() else None
            plan.done.append(".codex/config.toml: took out the tiffinai MCP server" + ("" if rest.strip() else "; the file is now empty, so it is deleted"))
        elif install.CODEX_SERVER_DEFINED.search(text):
            plan.kept.append(".codex/config.toml: the tiffinai server was changed by hand; left as it is")

    cache = project.root / CACHE_DIR
    if index:
        if cache.exists():
            plan.done.append(f"{CACHE_DIR}/: deleted the local index and the counts `tiffinai rework` keeps there")
        ignore = project.root / ".gitignore"
        if ignore.is_file() and GITIGNORE_BLOCK in (text := ignore.read_text(encoding="utf-8")):
            rest = text.replace("\n" + GITIGNORE_BLOCK, "", 1) if "\n\n" + GITIGNORE_BLOCK in text else text.replace(GITIGNORE_BLOCK, "", 1)
            plan.writes[".gitignore"] = rest.encode("utf-8") if rest.strip() else None
            plan.done.append(f".gitignore: took out the {CACHE_DIR}/ line" + ("" if rest.strip() else "; the file is now empty, so it is deleted"))
    elif cache.exists():
        plan.kept.append(f"{CACHE_DIR}/: the local index, ignored by git (add --index to delete it)")
    if project.context_dir.exists():
        plan.kept.append(f"{CONTEXT_DIR}/: your rules and core.md (delete the folder yourself if you want them gone)")
    if (project.root / ".github" / "CODEOWNERS").is_file():
        plan.kept.append(".github/CODEOWNERS: left as it is")
    return plan


def apply(project: Project, plan: Removal) -> None:
    for rel, data in plan.writes.items():
        path = project.root / rel
        if data is None:
            path.unlink(missing_ok=True)
        else:
            part = path.with_name(path.name + ".tiffinai-part")
            part.write_bytes(data)
            part.replace(path)
    if plan.remove_index:
        shutil.rmtree(project.root / CACHE_DIR, ignore_errors=True)
