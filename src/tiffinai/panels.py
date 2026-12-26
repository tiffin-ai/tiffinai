"""What the editor's pages show, answered by `tiffinai labs engine`: setup, the context of a task, insights and suggestions.

Thin on purpose, like `editor.py`: `footprint` says what `init` would write, `route` what a prompt would bring, `rework`,
`overhead` and `report` what was measured, and `suggest` tests the drafts of an agent. This only turns their answers into
what the protocol in docs/engine.md says. Nothing here writes in the project, except `suggest/add` for the rules a person
picked, and the index in `.tiffinai/` where there is one already.
"""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from .approval import visible
from .chunk import Chunk
from .project import CACHE_DIR, Project
from .replay import Replay

AGENT = "claude"  # whose hooks the context preview is about
MAX_DRAFTS_SIZE = 1_000_000  # bytes of a file with drafts
COMMITS_SHOWN, HITS_SHOWN, TEXT_SHOWN = 50, 5, 200  # of a replay: the newest commits, lines of each, characters of a line


def _failed(error: object) -> dict:
    return {"ok": False, "error": str(error)}


@dataclass(frozen=True)
class _Borrowed(Project):
    """A project whose local index is somewhere else."""

    cache: Path = Path()

    @property
    def cache_dir(self) -> Path:
        return self.cache


@contextmanager
def to_look_at(project: Project) -> Iterator[Project]:
    """The project, to read with its index. Before `init` there is none, and git doesn't ignore the folder yet: then
    the index is made in a temporary folder, so that looking leaves nothing behind."""
    if project.cache_dir.is_dir():
        yield project
        return
    folder = Path(tempfile.mkdtemp(prefix="tiffinai-look-"))
    try:
        yield _Borrowed(project.root, folder)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


# --- setting up ------------------------------------------------------------------------------------------


def init_preview(project: Project, params: dict) -> dict:
    """What `tiffinai init` would create and change, as `init --dry-run` finds out: on copies, in a temporary folder."""
    from .footprint import planned_init

    hooks, mcp, codex = (params.get(name, True) is not False for name in ("hooks", "mcp", "codex"))
    auto = params.get("autoImport")
    try:
        planned = planned_init(project, hooks, mcp, codex, auto if isinstance(auto, bool) else None, None)
    except (OSError, RuntimeError, ValueError) as error:
        return _failed(f"`tiffinai init` would stop here: {error}")
    notes = [f"It also builds a local index in {CACHE_DIR}/, which git ignores."]
    if hooks or mcp:
        what = "hooks and MCP server" if hooks and mcp else "hooks" if hooks else "MCP server"
        notes.append(f"An agent uses the {what} only after you approve them in the agent itself.")
    notes.append("Undo it with `tiffinai uninstall`. Your rules stay.")
    return {
        "ok": True, "root": str(project.root), "notes": notes,
        "changes": [{"action": p.action, "path": p.path, "why": p.purpose} for p in planned],
    }


# --- the context of a task --------------------------------------------------------------------------------


def context_preview(project: Project, params: dict) -> dict:
    """What the prompt hook of Claude Code would send for a task, as the first prompt of a session. A preview: nothing is
    sent to anyone, and the task is not kept."""
    from .compile import refresh_rules
    from .hooks import MIN_PROMPT_CHARS, _refresh_quietly
    from .index import Index
    from .route import DELIVERIES, build_context
    from .settings import delivery, map_with_prompts
    from .text import estimate_tokens

    task = str(params.get("task") or "")
    chosen, short = DELIVERIES[delivery(project)], len(task.strip()) < MIN_PROMPT_CHARS
    nothing = f"a prompt under {MIN_PROMPT_CHARS} characters brings no rules along" if short else ""
    with to_look_at(project) as here, Index(here.db_path) as index:
        refresh_rules(here, index)
        if with_map := map_with_prompts(project) and not short:
            _refresh_quietly(here, index)
        ctx = build_context(here, index, task, with_map=with_map, guess_files=False, agent=AGENT, delivery=chosen)
        if short or not (chosen.core or chosen.prompt):  # as the hook does it
            ctx.core, ctx.picked, ctx.overflow = "", [], []
        shown = {p.chunk.id for p in (*ctx.picked, *ctx.overflow)}
        found = {rule for rule, _score in index.search_chunks(task)}
        rest = [_rule(c, _why_not(c, task, found, chosen, nothing)) for c in index.all_chunks() if c.id not in shown]
    return {
        "delivery": chosen.name, "text": ctx.render(), "tokens": ctx.tokens, "budget": chosen.prompt,
        "core_tokens": estimate_tokens(ctx.core.strip()),
        "rules": [_rule(p.chunk, p.why) for p in ctx.picked],
        "left_out": [_rule(p.chunk, "did not fit the budget") for p in ctx.overflow],
        "not_sent": rest,
        "map": [e.path for e in ctx.map],
    }


def _rule(chunk: Chunk, why: str) -> dict:
    return {"id": chunk.id, "why": why, "source": chunk.source, "tokens": chunk.tokens}


def _why_not(chunk: Chunk, task: str, found: set[str], delivery, nothing: str) -> str:
    """Why a prompt doesn't bring this rule, in the order in which `route` leaves rules out. ``nothing``: why it brings none."""
    from .route import _about_task

    if chunk.enforced:
        return "is checked as code, not sent as text"
    if not chunk.for_agent(AGENT):
        return "Claude Code reads its file itself"
    if delivery.must_only and chunk.priority != "must":
        return f"the {delivery.name} delivery only sends rules of priority must"
    if not (delivery.core or delivery.prompt):
        return f"the {delivery.name} delivery sends no rules by itself"
    applies = chunk.scope == "global" or (chunk.id in found and _about_task(chunk, task))
    if applies and not nothing:
        return "did not fit the budget"  # `route` names only the first of these as left out
    if chunk.paths:
        return "comes when a file it is about is opened or edited"
    return nothing or "is not about this task"


# --- insights ---------------------------------------------------------------------------------------------


def insights_get(project: Project, params: dict) -> dict:
    """What was counted and measured in the last ``days``. Numbers only: no prompt, no code and no name of a file. A part
    that can't be read says so under ``errors``, and the others still answer."""
    days = max(1, min(int(params.get("days") or 30), 365))
    since = (date.today() - timedelta(days=days - 1)).isoformat()
    errors: dict[str, str] = {}

    def part(name: str, what: str, find: Callable[[], Any]) -> Any:
        try:
            return find()
        except Exception as error:  # noqa: BLE001 - one part that fails must not take the others with it
            errors[name] = f"{what} could not be read: {error or type(error).__name__}"
            return None

    measured = part("usage", "Claude Code's transcripts", lambda: _transcripts(project, since))
    unread = errors.get("usage", "")
    out = {
        "days": days, "since": since,
        "rework": part("rework", "The counts of broken rules", lambda: _rework(project, since)),
        "overhead": part("overhead", "What Tiffin AI adds", lambda: _overhead(project, measured)),
        "usage": part("usage", "What the sessions used", lambda: _usage(measured)) if measured else None,
        "errors": errors,
    }
    if unread and out["overhead"]:  # without this, it would look as if there were no sessions
        errors["overhead"] = f"What Tiffin AI did add is not measured. {unread}"
    return out


def _rework(project: Project, since: str) -> dict:
    """The same as `tiffinai rework --json`."""
    from . import rework
    from .chunk import load_chunks
    from .settings import counting

    return rework.load(project, since, counting(), load_chunks(project.context_dir, project.root)[0]).to_dict()


def _transcripts(project: Project, since: str):
    """Claude Code's sessions of this project since that day, added up as `tiffinai labs overhead` does; None if there
    are no transcripts at all."""
    from .report import SessionReport, analyse, analyse_all, claude_folders

    def read(path: Path) -> SessionReport:
        # A transcript is only ever added to, so one last written before that day has nothing of it.
        old = date.fromtimestamp(path.stat().st_mtime).isoformat() < since
        return SessionReport(path) if old else analyse(path)

    folders = claude_folders(project.root)
    return analyse_all(folders, since=since, read=read) if folders else None


def _overhead(project: Project, measured) -> dict:
    """What a session would get, from the rules as they are, and what the transcripts say it got: `labs overhead`."""
    from .overhead import expected
    from .report import AGAIN, OWN

    with to_look_at(project) as here:
        expect = expected(here)
    seen = None
    if measured is not None:
        own = measured.own
        seen = [{"label": label, "value": own[key]} for key, label in OWN.items() if own.get(key)]
        if seen:
            seen += [{"label": "in all", "value": sum(s["value"] for s in seen)}, {"label": "read again on later turns", "value": own.get(AGAIN, 0)}]
    mcp = expect["mcp"]
    return {
        "start": expect["core"] + expect["project_rules"], "by_file": expect["rules_by_file"], "by_task": expect["rules_by_task"],
        "map": expect["map_up_to"] if expect["map_with_prompts"] else None,
        "mcp_start": mcp["instructions"] + mcp["names"], "mcp_tools": sum(mcp["definitions"].values()),
        "measured": seen, "sessions": measured.sessions if measured is not None else 0,
    }


def _usage(measured) -> dict | None:
    """The totals of `tiffinai labs report --all`, from the transcripts themselves."""
    if not measured.sessions and not measured.subagent_runs:
        return None
    used = measured.usage
    items = [
        ("Prompts you typed", measured.prompts), ("Helpers (subagents) that ran", measured.subagent_runs), ("Model turns", measured.turns),
        ("Tokens in all", measured.total_tokens), ("Tokens read from the cache", used["cache_read_input_tokens"]),
        ("Tokens written to the cache", used["cache_creation_input_tokens"]), ("Tokens read without the cache", used["input_tokens"]),
        ("Tokens the model wrote", used["output_tokens"]),
    ]
    return {"sessions": measured.sessions, "items": [{"label": label, "value": value} for label, value in items]}


# --- suggestions from the project's instructions ------------------------------------------------------------


def suggest_brief(project: Project, params: dict) -> dict:
    """What an agent would read to draft checks, and where it writes them. The drafting is the agent's: Tiffin AI has no model."""
    from .suggest import existing_checks, instruction_files
    from .text import estimate_tokens

    drafts = _drafts_path(project)
    return {
        "files": [{"path": rel, "tokens": estimate_tokens(text)} for rel, text in instruction_files(project).items()],
        "existing": [c.id for c in existing_checks(project)],
        "drafts_file": str(drafts), "drafts_exist": drafts.is_file(), "prompt": "Run `tiffinai suggest` and follow it.",
    }


def _drafts_path(project: Project) -> Path:
    from .suggest import drafts_file

    return project.root / drafts_file(project)


def _drafts(project: Project, params: dict) -> str:
    """The drafts, as text or from a file: by default the one the agent was asked to write."""
    from .suggest import SuggestError

    text = params.get("text")
    if isinstance(text, str) and text.strip():
        data = text.encode("utf-8", "replace")
    else:
        path = project.root / str(params.get("file") or _drafts_path(project))
        if not path.is_file():
            raise SuggestError(f"There are no drafts in {path} yet. An agent writes them: ask it to run `tiffinai suggest` and follow it.")
        with path.open("rb") as fh:
            data = fh.read(MAX_DRAFTS_SIZE + 1)
    if len(data) > MAX_DRAFTS_SIZE:
        raise SuggestError("The drafts are larger than 1 MB, so they were not read. A few dozen checks take a small part of that.")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise SuggestError("The drafts are not UTF-8 text.") from None


def suggest_test(project: Project, params: dict) -> dict:
    """Every draft, tried on its examples and on past commits, as `tiffinai suggest --drafts` does. Saves nothing."""
    from .authoring import literal_of
    from .editor import fields_of
    from .suggest import SuggestError, _noisy, _what, test_drafts

    n = params.get("n")
    n = max(0, min(n, 1000)) if isinstance(n, int) and not isinstance(n, bool) else 200
    try:
        result = test_drafts(project, _drafts(project, params), n)
    except (SuggestError, RuntimeError, OSError) as error:
        return _failed(error)
    return {
        "ok": True,
        "suggestions": [
            {
                "id": visible(s.id), "quote": visible(s.quote), "source": s.source, "problem": visible(s.problem),
                "flags": visible(_what(s.draft)) if s.draft else "", "warnings": [visible(w) for w in s.warnings],
                "rule": fields_of(s.draft, literal_of(s.draft.pattern)) if s.draft else None, "text": s.draft.text() if s.draft else "",
                "past": replay_json(s.past) if s.past else None, "noisy": bool(s.past and _noisy(s.past)),
            }
            for s in result.checks
        ],
        "guidance": [{"quote": visible(quote), "reason": visible(reason)} for quote, reason in result.guidance],
    }


def suggest_add(project: Project, params: dict) -> dict:
    """Save the drafts a person picked, on trial: all of them, or none."""
    from .suggest import SuggestError, add

    ids = params.get("ids")
    if not isinstance(ids, list) or not ids or not all(isinstance(i, str) and i for i in ids):
        return _failed("Say which drafts to add.")
    try:
        saved = add(project, _drafts(project, params), ids)
    except (SuggestError, RuntimeError, OSError) as error:
        return _failed(error)
    return {"ok": True, "saved": [project.rel(path) for path in saved]}


def replay_json(past: Replay) -> dict:
    """A replay for a page: the newest commits it would have flagged, with long lines cut, and the totals of all."""
    notes = []
    if past.whole and past.flagged:
        notes.append(
            "Each commit is judged on its own. If the other file usually comes in a later commit of the same pull request, "
            "those commits look worse here than they will in a pull request."
        )
    if not past.commits:
        notes.append("There are no commits to try it on yet.")
    elif not past.relevant:
        notes.append("No commit touched the files it is about, so this says nothing about the rule yet.")
    elif not past.flagged:
        notes.append("Either nobody did this, or the rule misses it. Try it on a line you know is wrong.")
    if past.today:
        notes.append("Lines that match today are left alone: only new lines are checked.")
    if len(past.flagged) > COMMITS_SHOWN:
        notes.append(f"Only the newest {COMMITS_SHOWN} of the {len(past.flagged)} commits are listed.")
    return {
        "rule": past.rule, "asked": past.asked, "commits": past.commits, "relevant": past.relevant,
        "flagged": [
            {
                "commit": f.commit, "day": f.day, "subject": _cut(f.subject),
                "hits": [{"file": h.file, "line": h.line, "text": _cut(h.text)} for h in f.hits[:HITS_SHOWN]],
            }
            for f in past.flagged[:COMMITS_SHOWN]
        ],
        "flagged_total": len(past.flagged), "lines_total": sum(len(f.hits) for f in past.flagged),
        "today": past.today, "today_files": past.today_files, "whole": past.whole, "notes": notes,
    }


def _cut(text: str) -> str:
    text = visible(text)
    return text if len(text) <= TEXT_SHOWN else text[: TEXT_SHOWN - 3] + "..."
