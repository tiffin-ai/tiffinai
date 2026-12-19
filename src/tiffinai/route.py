"""Putting a task's context together: core, starting map and the rules that apply."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .chunk import PRIORITY_RANK, Chunk
from .index import Index
from .project import Project
from .text import any_glob, estimate_tokens, shares_enough

if TYPE_CHECKING:  # the hooks need it only when the map goes along with the prompts
    from .history import MapEntry

DEFAULT_BUDGET = 1500
# The most a map of 8 files took for 40 commit subjects of this repository (215 to 481 tokens). When the map is
# left out, its share stays unused: if rules grew into it, leaving it out would save nothing.
MAP_SHARE = 500
FILE_BUDGET = 1500  # tokens of rules sent when the agent opens one file; the rest come with the next file they match
MAP_FILES_FOR_RULES = 3  # how many of the map's top files may bring their path rules along


@dataclass(frozen=True)
class Delivery:
    """How much guidance the hooks send by themselves (`tiffinai settings delivery`). The checks run the same
    in all of them, and the MCP tools answer what they are asked."""

    name: str
    prompt: int  # tokens for what goes with a prompt: core.md, the map if it is on, and the rules
    file: int  # tokens of rules when the agent opens or edits a file
    hold_map_share: bool  # keep the map's share of ``prompt`` empty even when the map is off, as it always was
    must_only: bool  # only rules of priority "must"
    core: bool  # send core.md
    reopened: bool  # opening or editing a file again sends rules for it that didn't fit before


DELIVERIES = {
    d.name: d
    for d in (
        Delivery("legacy", DEFAULT_BUDGET, FILE_BUDGET, True, False, True, True),
        Delivery("comprehensive", 3000, 3000, False, False, True, False),
        Delivery("balanced", 1000, 600, False, False, True, False),
        Delivery("minimal", 600, 300, False, True, True, False),
        Delivery("enforcement-only", 0, 0, False, False, False, False),
    )
}
LEGACY = DELIVERIES["legacy"]


def _wanted(chunks: list[Chunk], delivery: Delivery) -> list[Chunk]:
    return [c for c in chunks if c.priority == "must"] if delivery.must_only else chunks


@dataclass
class Pick:
    chunk: Chunk
    score: float
    why: str


@dataclass
class Context:
    task: str
    core: str
    map: list[MapEntry]
    picked: list[Pick]
    overflow: list[Pick] = field(default_factory=list)
    budget: int = DEFAULT_BUDGET

    def render(self) -> str:
        parts: list[str] = []
        if self.core.strip():
            parts.append(self.core.strip())
        if self.map:
            from .history import render_map

            parts.append(render_map(self.map))
        if self.picked:
            lines = ["Project rules for this task:"]
            by_type: dict[str, list[Pick]] = {}
            for p in self.picked:
                by_type.setdefault(p.chunk.type, []).append(p)
            for t in ("rule", "procedure", "concept", "reference"):
                for p in sorted(by_type.get(t, []), key=lambda p: p.chunk.id):
                    lines.append(f"- [{p.chunk.id}] {p.chunk.render()}")
            parts.append("\n".join(lines))
        if self.overflow:
            lines = ["Related rules not included (fetch with the `expand` tool if needed):"]
            lines += [f"- {p.chunk.summary()}" for p in sorted(self.overflow, key=lambda p: p.chunk.id)]
            parts.append("\n".join(lines))
        return "\n\n".join(parts)

    @property
    def tokens(self) -> int:
        return estimate_tokens(self.render())


def _about_task(chunk: Chunk, task: str) -> bool:
    """A rule found by text search is included only if it is really about the task (see
    ``shares_enough``): one shared common word like "part" doesn't pull in a long rule."""
    title = f"{chunk.description} {chunk.id} {' '.join(chunk.tags)}"
    return shares_enough(task, f"{title}\n{chunk.body}\n{chunk.why}", title)


def select_rules(
    chunks: list[Chunk], index: Index, task: str, files: list[str], budget: int, likely: list[str] = (),
    told: Callable[[str, str], bool] = lambda _name, _text: False,
) -> tuple[list[Pick], list[Pick]]:
    """Pick the chunks that apply, packed into ``budget``: global ones, then rules whose paths match
    ``files`` (named by the task or edited by the agent), then rules whose paths match ``likely``
    files (the top of the map: a guess, so they rank lower), then text matches. Those the agent was
    ``told`` before are left out first, so they take no room from the others."""
    # Rules with an `enforce` field are checked as code, never sent as text.
    by_id = {c.id: c for c in chunks if not c.enforced and not told("rule " + c.id, c.render())}
    candidates: dict[str, Pick] = {}

    for c in by_id.values():
        if c.scope == "global":
            candidates[c.id] = Pick(c, 10.0, "applies everywhere")
    for c in by_id.values():
        if not c.paths or c.id in candidates:
            continue
        matched = [f for f in files if any_glob(f, c.paths)]
        guessed = [f for f in likely if any_glob(f, c.paths)]
        if matched:
            candidates[c.id] = Pick(c, 8.0, f"matches `{matched[0]}`")
        elif guessed:
            candidates[c.id] = Pick(c, 6.0, f"matches `{guessed[0]}`, near the top of the map")
    for chunk_id, score in index.search_chunks(task):
        c = by_id.get(chunk_id)
        if c and chunk_id not in candidates and _about_task(c, task):
            candidates[chunk_id] = Pick(c, min(score, 7.9), "matches the task text")

    ordered = sorted(
        candidates.values(), key=lambda p: (PRIORITY_RANK.get(p.chunk.priority, 1), -p.score, p.chunk.id)
    )
    picked, overflow, used = [], [], 0
    for p in ordered:
        cost = p.chunk.tokens + 6
        if used + cost <= budget:
            picked.append(p)
            used += cost
        else:
            overflow.append(p)
    return picked, overflow[:8]


def rules_for_file(chunks: list[Chunk], rel: str, delivery: Delivery = LEGACY) -> list[Chunk]:
    """The rules whose paths match a file, the most important first. Among equals, a rule about this
    part of the repo comes before one about every file of a kind (``**/*.py``)."""
    matching = []
    for c in _wanted(chunks, delivery):
        globs = [p for p in c.paths if any_glob(rel, [p])] if not c.enforced else []
        if globs:
            matching.append((PRIORITY_RANK.get(c.priority, 1), all(g.startswith("**/*.") for g in globs), c.id, c))
    return [c for *_, c in sorted(matching, key=lambda m: m[:3])]


def build_context(
    project: Project,
    index: Index,
    task: str,
    files: list[str] | None = None,
    budget: int = DEFAULT_BUDGET,
    with_map: bool = True,
    map_size: int = 8,
    edited: list[str] | None = None,
    guess_files: bool = True,
    told: Callable[[str, str], bool] = lambda _name, _text: False,
    agent: str | None = None,
    delivery: Delivery | None = None,
) -> Context:
    """``delivery``: what the hooks send by themselves; it sets ``budget``. None, for MCP and the commands:
    what they were asked for, as always. ``edited``: files the agent already edited this session. They steer the map, and rules
    attached to their paths apply, just like files the task names. ``guess_files``: also send the
    rules for the map's top files. The hooks don't: those rules come once the agent opens the files.
    ``told`` says which texts the agent has already, by name: they are left out. ``agent``: "claude" or "codex",
    which gets nothing from the instruction files it reads by itself. None for MCP and the commands.

    Without the map, or once core.md has been sent, the room they would take stays empty."""
    edited = [project.rel(f) for f in (edited or [])]
    files = list(dict.fromkeys([project.rel(f) for f in (files or [])] + edited))
    entries, map_tokens = [], MAP_SHARE
    if with_map:
        from .history import render_map, task_map

        entries = task_map(project, index, task, k=map_size, edited=edited)
        map_tokens = estimate_tokens(render_map(entries))
    # Only the map's best guesses bring their path rules along: a file ranked 6th is too weak a
    # guess to justify sending the rules attached to it.
    likely = [e.path for e in entries[:MAP_FILES_FOR_RULES] if e.path not in files] if guess_files else []
    from .compile import RULE_AGENT_CORES, RULE_CORE

    core = json.loads(index.get_meta(RULE_AGENT_CORES) or "{}").get(agent) if agent else None
    if core is None:
        core = index.get_meta(RULE_CORE)
    if core is None:  # callers that construct an index directly for replay and evaluation
        core = project.core_text()
    if delivery is not None:
        budget = delivery.prompt
        if not delivery.core:
            core = ""
        if not with_map and not delivery.hold_map_share:
            map_tokens = 0
    rule_budget = max(0, budget - estimate_tokens(core) - map_tokens)
    chunks = _wanted([c for c in index.all_chunks() if c.for_agent(agent)], delivery or LEGACY)
    picked, overflow = select_rules(chunks, index, task, files, rule_budget, likely, told)
    return Context(task, "" if told("core", core) else core, entries, picked, overflow, budget)


def essentials(
    project: Project, index: Index, told: Callable[[str, str], bool], agent: str | None = None, delivery: Delivery | None = None,
) -> Context:
    """What applies whatever the task is: core.md and the rules for the whole project."""
    return build_context(project, index, "", with_map=False, told=told, agent=agent, delivery=delivery)
