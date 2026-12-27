"""What is set up, and what is not: the summary at the end of `tiffinai init`, and `tiffinai doctor`.

It reads the project's files and settings and changes nothing: it never builds the index, runs a rule's
command, asks the network, or says an agent is connected, since only the agent can know that. It counts
what agents are sent as guidance apart from what is checked, so a long list of instructions isn't taken
for a long list of checks.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import sys
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import PurePosixPath

from . import __version__
from .project import CONTEXT_DIR, Project

OK, NOTE, WARN, ERROR = "ok", "note", "warn", "error"  # a note is how things are; warn and error want a fix
OVERDUE = "Review overdue"
IGNORED = "Owner or review date ignored"


@dataclass
class Item:
    label: str
    status: str
    detail: str
    fix: str = ""
    rules: list[dict] = field(default_factory=list)  # the rules it is about, where it names some


@dataclass
class Section:
    name: str
    items: list[Item] = field(default_factory=list)

    def add(self, label: str, status: str, detail: str, fix: str = "", rules: list[dict] | None = None) -> None:
        self.items.append(Item(label, status, detail, fix, rules or []))


@dataclass
class Overdue:
    """A rule whose review_by date has passed."""

    id: str
    owner: str | None
    review_by: str
    source: str


@dataclass
class Rules:
    """What the rules amount to. Each rule is counted once, in the first of these that fits it."""

    imported: int = 0  # sections of CLAUDE.md, AGENTS.md and the like that an agent doesn't read by itself, so is sent
    known: int = 0  # sections every agent already reads itself: not sent, only found by the MCP tools and commands
    core: str = "set"  # core.md: "set", "template" (not sent until it is filled in) or "empty"
    guidance: int = 0  # rules in .context/rules/ without a check
    blocking: int = 0  # rules with a check that fails a change
    trial: int = 0  # rules with a check that only reports
    waiting: list[str] = field(default_factory=list)  # of those with a check: ids whose command you haven't allowed
    drafts: int = 0  # .context/rules/_*.md, not loaded; init's two examples are not counted
    rejected: dict[str, str] = field(default_factory=dict)  # files that could not be read: why
    errors: list[str] = field(default_factory=list)
    overdue: list[Overdue] = field(default_factory=list)  # rules whose review_by date has passed, oldest first
    ignored: list[dict] = field(default_factory=list)  # an owner or review_by that can't be used: id, source, field, problem

    @property
    def checks(self) -> int:
        return self.blocking + self.trial


def count_rules(project: Project, today: date | None = None) -> Rules:
    """Read the rules as a build would, without writing the index."""
    from .approval import Approvals
    from .chunk import TOOLS
    from .compile import _inputs, _inspect_inputs, review_date, unfilled

    today = today or date.today()

    result = _inspect_inputs(project, _inputs(project, remember=False))
    rules = Rules(rejected=dict(result.rejected), errors=list(result.errors), ignored=list(result.ignored))
    rules.core = "template" if unfilled(project.core_text()) else "set" if result.core.strip() else "empty"
    approvals = Approvals(project)
    for chunk in result.chunks:
        if not chunk.source.startswith(f"{CONTEXT_DIR}/"):
            if chunk.agents and all(agent == TOOLS for agent in chunk.agents):
                rules.known += 1
            else:
                rules.imported += 1
        elif not chunk.enforced:
            rules.guidance += 1
        else:
            if chunk.trial:
                rules.trial += 1
            else:
                rules.blocking += 1
            if chunk.command and not approvals.allows(chunk):
                rules.waiting.append(chunk.id)
        due = review_date(chunk.review_by)
        if due and due < today:
            rules.overdue.append(Overdue(chunk.id, chunk.owner, chunk.review_by, chunk.source))
    rules.overdue.sort(key=lambda o: (o.review_by, o.id))
    folder = project.context_dir / "rules"
    if folder.is_dir():
        rules.drafts = sum(1 for p in folder.rglob("_*.md") if not p.name.startswith("_example-"))
    return rules


def _read_json(path) -> tuple[dict | None, str]:
    """A settings file: (its data, "") or (None, what is wrong). Missing is ({}, "")."""
    if not path.exists():
        return {}, ""
    try:
        data = json.loads(path.read_text(encoding="utf-8") or "{}")
    except (OSError, ValueError) as error:
        return None, f"can't be read: {error}"
    return (data, "") if isinstance(data, dict) else (None, "is not a JSON object")


def _commands(hooks: dict, event: str) -> list[str]:
    entries = hooks.get(event) if isinstance(hooks, dict) else None
    return [
        h.get("command", "")
        for entry in (entries if isinstance(entries, list) else []) if isinstance(entry, dict)
        for h in (entry.get("hooks") if isinstance(entry.get("hooks"), list) else []) if isinstance(h, dict)
    ]


def _hooks(
    section: Section, label: str, project: Project, rel: str, wanted: dict[str, str], runtime: str, plugin: bool = False,
) -> bool:
    """Check one agent's hook file for Tiffin AI's hooks. Returns whether any of ours are there, or in the ``plugin``."""
    data, problem = _read_json(project.root / rel)
    if data is None:
        section.add(label, ERROR, f"{rel} {problem}", f"Fix {rel}; then run `tiffinai init` again.")
        return False
    hooks = data.get("hooks") or {}
    found = {event: _commands(hooks, event).count(command) for event, command in wanted.items()}
    if plugin and not all(found.values()):
        section.add(label, OK, f"run by the Claude Code plugin{', with those in ' + rel if any(found.values()) else ''}")
        return True
    if not any(found.values()):
        section.add(label, NOTE, f"not set up in {rel}", "`tiffinai init` sets them up.")
        return False
    missing = [event for event, n in found.items() if not n]
    twice = [event for event, n in found.items() if n > 1]
    if missing:
        section.add(label, WARN, f"in {rel}, but without {', '.join(missing)}: set up by an older version", "Run `tiffinai init` to add them.")
    elif twice:
        section.add(label, WARN, f"{', '.join(twice)} is in {rel} more than once, so it runs more than once", f"Remove the extra entries from {rel}.")
    else:
        section.add(label, OK, f"set up in {rel}; {runtime}")
    return True


def _codex_server(project: Project) -> tuple[bool | None, str]:
    path = project.root / ".codex" / "config.toml"
    if not path.exists():
        return False, ""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as error:
        return None, str(error)
    try:
        import tomllib
    except ImportError:  # Python 3.10
        from .install import CODEX_SERVER_DEFINED, CODEX_SERVER_ENTRY, CODEX_SERVER_TABLE

        table = CODEX_SERVER_TABLE.search(text)
        return bool(CODEX_SERVER_DEFINED.search(text) or (table and CODEX_SERVER_ENTRY.search(table[1]))), ""
    try:
        servers = tomllib.loads(text).get("mcp_servers", {})
    except ValueError as error:
        return None, f"is not valid TOML: {error}"
    return isinstance(servers, dict) and "tiffinai" in servers, ""


def integrations(project: Project) -> Section:
    from .install import (
        CODEX_PROMPT_COMMAND, CODEX_STOP_COMMAND, HELPER_COMMAND, OLD_FILE_TOOLS, POST_EDIT_COMMAND, PROMPT_COMMAND,
        STOP_COMMAND,
    )
    from .plugin import enabled

    section = Section("Agents")
    claude = {"UserPromptSubmit": PROMPT_COMMAND, "PostToolUse": POST_EDIT_COMMAND, "SubagentStart": HELPER_COMMAND, "Stop": STOP_COMMAND}
    plugin = enabled(project.root)
    any_hooks = _hooks(section, "Claude Code hooks", project, ".claude/settings.json", claude, "Claude Code asks you to trust them", plugin)
    settings, _ = _read_json(project.root / ".claude/settings.json")
    for entry in ((settings or {}).get("hooks") or {}).get("PostToolUse", []) if isinstance(settings, dict) else []:
        if isinstance(entry, dict) and entry.get("matcher") == OLD_FILE_TOOLS and POST_EDIT_COMMAND in _commands({"x": [entry]}, "x"):
            section.add("Claude Code rules on opening a file", WARN, "the edit hook doesn't run when a file is read", "Run `tiffinai init` to update it.")
    codex = {"UserPromptSubmit": CODEX_PROMPT_COMMAND, "Stop": CODEX_STOP_COMMAND}
    any_hooks |= _hooks(section, "Codex hooks", project, ".codex/hooks.json", codex, "Codex runs them once you review them with /hooks")

    mcp, problem = _read_json(project.root / ".mcp.json")
    if mcp is None:
        section.add("MCP server (Claude Code)", ERROR, f".mcp.json {problem}", "Fix .mcp.json; then run `tiffinai init` again.")
    elif "tiffinai" in (mcp.get("mcpServers") or {}):
        section.add("MCP server (Claude Code)", OK, "registered in .mcp.json; Claude Code asks you to approve it")
    elif plugin:
        section.add("MCP server (Claude Code)", OK, "started by the Claude Code plugin")
    else:
        section.add("MCP server (Claude Code)", NOTE, "not registered in .mcp.json", "`tiffinai init` registers it.")
    codex_mcp, problem = _codex_server(project)
    if codex_mcp is None:
        section.add("MCP server (Codex)", ERROR, f".codex/config.toml {problem}", "Fix .codex/config.toml.")
    elif codex_mcp:
        section.add("MCP server (Codex)", OK, "registered in .codex/config.toml")
    else:
        section.add("MCP server (Codex)", NOTE, "not registered in .codex/config.toml", "`tiffinai init` registers it.")

    on_path = shutil.which("tiffinai")
    if on_path:
        section.add("tiffinai on PATH", OK, on_path)
    elif any_hooks or codex_mcp or (mcp and "tiffinai" in (mcp.get("mcpServers") or {})):
        section.add(
            "tiffinai on PATH", ERROR, "not found: agents run `tiffinai` for their hooks and MCP server, and can't",
            "Install it for your user: `uv tool install tiffinai`.",
        )
    return section


def _index_state(project: Project) -> tuple[str, str]:
    """Whether the index says what the rule files say now. Opened read-only: looking must not change it."""
    from .compile import RULE_DIGEST, _inputs

    if not project.db_path.exists():
        return NOTE, "not built yet; the first prompt builds it, or `tiffinai build`"
    try:
        db = sqlite3.connect(f"{project.db_path.as_uri()}?mode=ro", uri=True)
        try:
            row = db.execute("SELECT value FROM meta WHERE key = ?", (RULE_DIGEST,)).fetchone()
        finally:
            db.close()
    except sqlite3.Error as error:
        return WARN, f"can't be read ({error}); `tiffinai build` makes it again"
    if row and row[0] == _inputs(project, remember=False).digest():
        return OK, "up to date with the rule files"
    return NOTE, "older than the rule files; the next prompt or `tiffinai build` catches it up"


def diagnose(project: Project, today: date | None = None) -> list[Section]:
    from .settings import auto_import_enabled

    here = Section("Tiffin AI")
    here.add("Version", OK, __version__)
    here.add("Python", OK if sys.version_info >= (3, 10) else ERROR, ".".join(map(str, sys.version_info[:3])))

    setup = Section("Project")
    setup.add("Folder", OK, str(project.root))
    if project.is_git:
        setup.add("Git", OK, "a git repository: changes are compared with its default branch")
    else:
        setup.add("Git", WARN, "not a git repository: `check` can only look at whole files you name", "Run `git init`, or `tiffinai check --all <files>`.")
    if not project.context_dir.exists():
        setup.add(f"{CONTEXT_DIR}/", ERROR, "missing: this project isn't set up", "Run `tiffinai init`.")
        return [here, setup, integrations(project), _mining()]
    setup.add(f"{CONTEXT_DIR}/", OK, "present")
    setup.add("Automatic refresh", OK if auto_import_enabled(project) else NOTE,
              "on: instruction files and rules are read again when they change" if auto_import_enabled(project)
              else "off: only the rules in .context/ are used", "" if auto_import_enabled(project) else "`tiffinai init --auto-import` turns it on.")
    status, detail = _index_state(project)
    setup.add("Index", status, detail)

    rules = count_rules(project, today)
    found = Section("Rules")
    for label, status, detail, fix in rule_lines(rules):
        found.add(label, status, detail, fix, {OVERDUE: [asdict(o) for o in rules.overdue], IGNORED: rules.ignored}.get(label))
    return [here, setup, found, integrations(project), _mining()]


def _mining() -> Section:
    section = Section("Optional")
    if shutil.which("gh"):
        section.add("GitHub CLI", OK, "found, for `tiffinai mine` (not signed-in status: that would ask GitHub)")
    else:
        section.add("GitHub CLI", NOTE, "not found; `tiffinai mine` needs it, or comments saved to a file with --from",
                    "Install it from https://cli.github.com/ and run `gh auth login`.")
    return section


def rule_lines(rules: Rules) -> list[tuple[str, str, str, str]]:
    """The rules, as (label, status, detail, fix), for init's summary and for doctor."""
    out = [("Guidance for agents", OK if rules.imported + rules.guidance else NOTE,
            f"{rules.imported} from your instruction files that agents don't read by themselves, "
            f"{rules.guidance} rules in {CONTEXT_DIR}/rules/ without a check", "")]
    if rules.known:
        out.append(("Already read by agents", OK, f"{rules.known} sections of your instruction files, which every agent reads "
                    "itself: not sent again, only found by the MCP tools", ""))
    if rules.core == "template":
        out.append(("Project core", NOTE, f"{CONTEXT_DIR}/core.md is still the template, so agents aren't sent it: fill in the stack, the tests and the top rules",
                    f"Fill in {CONTEXT_DIR}/core.md: the stack, how to run the tests, the top rules."))
    if rules.checks:
        out.append(("Checks", OK, f"{rules.blocking} that fail a change, {rules.trial} on trial (report only)", ""))
    else:
        out.append(("Checks", NOTE, "none yet: agents get your instructions as guidance, but nothing is checked",
                    "Write one with `tiffinai rule add`, or ask your agent to run `tiffinai suggest`: it drafts them from your instructions."))
    if rules.waiting:
        names = ", ".join(rules.waiting)
        out.append(("Waiting for you", WARN, f"{names} {'runs a command' if len(rules.waiting) == 1 else 'run commands'} you haven't allowed, so not checked on this computer",
                    "Read them, then `tiffinai approve`."))
    if rules.drafts:
        out.append(("Drafts", NOTE, f"{rules.drafts} not in use (file names starting with _)", "Review each, then rename it without the _."))
    if rules.overdue:
        names = "; ".join(f"{o.id} ({o.owner or 'no owner'}, due {o.review_by})" for o in rules.overdue)
        n = len(rules.overdue)
        out.append((OVERDUE, WARN, f"{n} rule{'' if n == 1 else 's'} past {'its' if n == 1 else 'their'} review_by date: {names}",
                    "Ask the owner to look again: keep the rule and set a later review_by, change it, or delete it."))
    if rules.ignored:
        problems = "; ".join(f"{i['id']}: {i['problem']}" for i in rules.ignored)
        out.append((IGNORED, WARN, problems, f"Fix the field in each rule's file in {CONTEXT_DIR}/rules/; the rule's check still runs."))
    if rules.rejected or rules.errors:
        names = ", ".join(PurePosixPath(src).name for src in rules.rejected) or "; ".join(rules.errors[:3])
        out.append(("Could not be read", WARN, names, "`tiffinai build` says what is wrong with each."))
    return out


def worst(sections: list[Section]) -> str:
    levels = [i.status for s in sections for i in s.items]
    return ERROR if ERROR in levels else WARN if WARN in levels else OK


def to_json(sections: list[Section]) -> str:
    def item(i: Item) -> dict:
        data = asdict(i)
        if not data["rules"]:
            del data["rules"]
        return data

    return json.dumps({
        "version": __version__,
        "status": worst(sections),
        "sections": [{"name": s.name, "items": [item(i) for i in s.items]} for s in sections],
    }, indent=2)


MARK = {OK: "ok", NOTE: "--", WARN: "!!", ERROR: "XX"}


def to_text(sections: list[Section]) -> str:
    lines = []
    for section in sections:
        lines.append(section.name)
        width = max(len(i.label) for i in section.items)
        for item in section.items:
            lines.append(f"  {MARK[item.status]}  {item.label.ljust(width)}  {item.detail}")
            if item.fix and item.status in (WARN, ERROR):
                lines.append(f"      {' ' * width}  {item.fix}")
        lines.append("")
    verdict = {OK: "Nothing to fix.", WARN: "Some things want a look: see !! above.", ERROR: "Something is broken: see XX above."}
    lines.append(verdict[worst(sections)])
    return "\n".join(lines)
