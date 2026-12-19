"""Which model and effort a task needs, worked out from its complexity (``complexity``), within what the user allows.

Recommending is all this does. Applying a model needs an agent that can be told one before it starts work, such
as Claude Code's `--model` and `--effort`; a hook can't change the model of a running conversation, so outside a
session Tiffin AI starts itself, a recommendation stays a recommendation.

What the user allows lives in their home folder (`~/.tiffinai/settings.json`, "routing"): the mode, the most
expensive model tier and the highest effort. A repository can only add protected paths, which make routing more
careful; it can never turn routing on, raise the ceiling or name a model.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .complexity import DEFAULT_PROTECTED, Assessment

MODEL_TIERS = ("economy", "standard", "advanced", "maximum")
EFFORTS = ("minimal", "low", "medium", "high", "xhigh", "max")
MODES = ("off", "advisory", "shadow", "automatic", "locked")
DEFAULT_MODE = "off"

# What each complexity tier needs. None: keep what the user chose.
NEEDS: dict[str, tuple[str | None, str | None]] = {
    "trivial": ("economy", "low"),
    "simple": ("economy", "low"),
    "standard": ("standard", "medium"),
    "complex": ("advanced", "high"),
    "critical": (None, None),  # sensitive: never chosen down for the user
    "unknown": (None, None),  # nothing to go on
}


@dataclass(frozen=True)
class Agent:
    name: str
    label: str
    models: dict[str, str]  # tier -> what the agent takes for it
    efforts: tuple[str, ...]  # the effort values it documents
    how: str  # how a model and effort are given to it
    verified: str  # where the above was checked, and when
    command: str = ""  # its executable


AGENTS = {
    "claude": Agent(
        "claude", "Claude Code",
        # By list price (prices.py, checked 2026-12-13): Haiku 5.5 < Sonnet 5.5 < Opus 5.5 < Fable 5.2.
        {"economy": "claude-haiku-5-5", "standard": "claude-sonnet-5-5", "advanced": "claude-opus-5-5", "maximum": "claude-fable-5-2"},
        ("low", "medium", "high", "xhigh", "max"),
        "claude --model <model> --effort <level>, when a session starts",
        "claude --help of Claude Code 2.1.345, 2026-12-19",
        "claude",
    ),
    "codex": Agent(
        "codex", "OpenAI Codex CLI",
        # By list price (prices.py, checked 2026-12-13): luna < terra < sol < astra.
        {"economy": "gpt-6-luna", "standard": "gpt-6.2-sol", "advanced": "gpt-6.3-astra", "maximum": "gpt-6.3-astra"},
        ("low", "medium", "high", "xhigh", "max"),
        "codex --model <model> -c model_reasoning_effort=<level>",
        "official docs read 2026-12-19 (learn.chatgpt.com); Codex is not installed where this was written, so not run",
        "codex",
    ),
}


@dataclass
class Limits:
    """What the user allows. Read from their home folder only."""

    mode: str = DEFAULT_MODE
    max_model: str = "maximum"  # a tier
    max_effort: str = "max"
    protected: list[str] = field(default_factory=lambda: list(DEFAULT_PROTECTED))


@dataclass
class Recommendation:
    agent: str
    complexity: Assessment
    tier: str | None  # model tier recommended, None to keep the user's
    effort: str | None  # effort recommended, None to keep the user's
    model: str | None  # what the agent takes for that tier
    effort_value: str | None  # the agent's own value for the effort
    selected_model: str | None  # what the user chose, if known
    selected_effort: str | None
    capped: bool = False  # the ceiling lowered what the task needed
    notes: list[str] = field(default_factory=list)

    @property
    def keeps_selection(self) -> bool:
        return self.tier is None

    def to_json(self) -> dict:
        return {
            "agent": self.agent, "complexity": self.complexity.to_json(),
            "requested": {"model": self.selected_model, "effort": self.selected_effort},
            "recommended": {"tier": self.tier, "model": self.model, "effort": self.effort_value, "keeps_selection": self.keeps_selection},
            "capped_by_ceiling": self.capped, "notes": self.notes,
        }


def _clamp(value: str, ceiling: str, order: tuple[str, ...]) -> tuple[str, bool]:
    if value in order and ceiling in order and order.index(value) > order.index(ceiling):
        return ceiling, True
    return value, False


def effort_for(agent: Agent, effort: str) -> str | None:
    """The agent's own value for a logical effort, or the nearest it documents below it; None if it has none."""
    if not agent.efforts:
        return None
    if effort in agent.efforts:
        return effort
    lower = [e for e in agent.efforts if EFFORTS.index(e) <= EFFORTS.index(effort)] if effort in EFFORTS else []
    return lower[-1] if lower else agent.efforts[0]


def recommend(
    assessment: Assessment, agent: str = "claude", limits: Limits | None = None,
    selected_model: str | None = None, selected_effort: str | None = None,
) -> Recommendation:
    limits = limits or Limits()
    spec = AGENTS.get(agent)
    tier, effort = NEEDS[assessment.tier]
    notes = []
    if limits.mode == "locked":
        tier, effort = None, None
        notes.append("Routing is locked: your selection is kept.")
    elif tier is None:
        notes.append(
            "Sensitive work: your selection is kept." if assessment.tier == "critical" else "Not enough to go on: your selection is kept."
        )
    capped = False
    if tier is not None:
        tier, capped_model = _clamp(tier, limits.max_model, MODEL_TIERS)
        effort, capped_effort = _clamp(effort, limits.max_effort, EFFORTS)
        capped = capped_model or capped_effort
        if capped:
            notes.append(f"Lowered to your ceiling ({limits.max_model}, {limits.max_effort} effort).")
    if spec is None:
        notes.append(f"Tiffin AI doesn't know how to give {agent} a model: the tier is advice only.")
    model = spec.models.get(tier) if spec and tier else None
    effort_value = effort_for(spec, effort) if spec and effort else None
    if spec and effort and effort_value != effort:
        notes.append(f"{spec.label} has no '{effort}' effort; nearest: {effort_value}.")
    return Recommendation(agent, assessment, tier, effort, model, effort_value, selected_model, selected_effort, capped, notes)


def read_limits(home: Path | None = None, project=None) -> Limits:
    """The user's limits from their home folder, plus protected paths a project adds. Anything else a project's
    settings say about routing is ignored."""
    from .settings import _load, own_file, project_file

    limits = Limits()
    try:
        mine = _load(own_file(home)).get("routing") or {}
    except ValueError:
        mine = {}
    if isinstance(mine, dict):
        if mine.get("mode") in MODES:
            limits.mode = mine["mode"]
        if mine.get("max_model") in MODEL_TIERS:
            limits.max_model = mine["max_model"]
        if mine.get("max_effort") in EFFORTS:
            limits.max_effort = mine["max_effort"]
        limits.protected += [p for p in mine.get("protected_paths") or [] if isinstance(p, str)]
    if project is not None:
        try:
            theirs = _load(project_file(project)).get("routing") or {}
        except ValueError:
            theirs = {}
        if isinstance(theirs, dict):
            limits.protected += [p for p in theirs.get("protected_paths") or [] if isinstance(p, str)]
    limits.protected = list(dict.fromkeys(limits.protected))
    return limits


def set_limit(key: str, value: str, home: Path | None = None) -> None:
    """Change one of the user's routing limits, in their home folder."""
    from .settings import _load, _set, own_file

    allowed = {"mode": MODES, "max_model": MODEL_TIERS, "max_effort": EFFORTS}
    if key not in allowed or value not in allowed[key]:
        raise ValueError(f"{key} takes one of: {', '.join(allowed.get(key, ()))}")
    path = own_file(home)
    current = _load(path).get("routing")
    _set(path, "routing", {**(current if isinstance(current, dict) else {}), key: value})


def to_text(r: Recommendation, limits: Limits) -> str:
    spec = AGENTS.get(r.agent)
    a = r.complexity
    lines = [
        "Tiffin AI: routing recommendation",
        "",
        f"  Agent              {spec.label if spec else r.agent}",
        f"  Your ceiling       {limits.max_model} model, {limits.max_effort} effort (mode: {limits.mode})",
        f"  Complexity         {a.tier} (certainty {a.certainty}, a heuristic)",
        f"  Risk               {', '.join(a.risks) if a.risks else 'none found'}",
    ]
    if r.keeps_selection:
        lines.append(f"  Recommended        keep your selection{f' ({r.selected_model})' if r.selected_model else ''}")
    else:
        lines.append(f"  Recommended        {r.tier}: {r.model or 'no model known for this agent'}, effort {r.effort_value or 'not settable'}")
    lines += ["", "  Why:"] + [f"    {line}" for line in a.reasons + r.notes]
    lines += ["", "  Recommendation only: nothing was changed."]
    return "\n".join(lines)


# --- what shadow and advisory routing recorded ------------------------------------------------------------
# One row per prompt: when, the tiers and the risk categories. Never the prompt, file names or rule text.

RECORDS = "routing.db"


def _records(project):
    import sqlite3

    project.cache_dir.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(project.cache_dir / RECORDS)
    db.execute(
        "CREATE TABLE IF NOT EXISTS decisions (ts INTEGER, mode TEXT, agent TEXT, tier TEXT, certainty TEXT, risks TEXT,"
        " recommended TEXT, effort TEXT, files INTEGER, rules INTEGER)"
    )
    return db


def record(project, r: Recommendation, mode: str) -> None:
    import time

    db = _records(project)
    try:
        with db:
            db.execute(
                "INSERT INTO decisions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (int(time.time()), mode, r.agent, r.complexity.tier, r.complexity.certainty, ",".join(r.complexity.risks),
                 r.tier or "keep", r.effort or "keep", len(r.complexity.files), r.complexity.rules),
            )
    finally:
        db.close()


def report(project, days: int = 30) -> dict:
    import time

    path = project.cache_dir / RECORDS
    if not path.exists():
        return {"days": days, "prompts": 0, "tiers": {}, "recommended": {}, "risks": {}}
    db = _records(project)
    try:
        since = int(time.time()) - days * 86400
        rows = db.execute("SELECT tier, recommended, risks FROM decisions WHERE ts >= ?", (since,)).fetchall()
    finally:
        db.close()
    tiers, recommended, risks = {}, {}, {}
    for tier, rec, risk in rows:
        tiers[tier] = tiers.get(tier, 0) + 1
        recommended[rec] = recommended.get(rec, 0) + 1
        for name in filter(None, risk.split(",")):
            risks[name] = risks.get(name, 0) + 1
    return {"days": days, "prompts": len(rows), "tiers": tiers, "recommended": recommended, "risks": risks}


def report_text(data: dict) -> str:
    if not data["prompts"]:
        return (
            f"Nothing recorded in the last {data['days']} days. Routing records prompts only in shadow or advisory mode: "
            "`tiffinai labs routing set mode shadow`."
        )
    lines = [f"Routing in the last {data['days']} days: {data['prompts']} prompts. Recommendations only; no model was changed.", ""]
    for title, key in (("Complexity", "tiers"), ("Recommended model tier", "recommended"), ("Sensitive", "risks")):
        if data[key]:
            lines.append(f"  {title}: " + ", ".join(f"{k} {v}" for k, v in sorted(data[key].items(), key=lambda kv: -kv[1])))
    lines += ["", "Which model actually ran, and what it cost, is in `tiffinai labs report` and `tiffinai labs savings`."]
    return "\n".join(lines)


def forget(project) -> None:
    (project.cache_dir / RECORDS).unlink(missing_ok=True)
