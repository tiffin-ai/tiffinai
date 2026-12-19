"""Which model and effort a task needs, worked out from its complexity (``complexity``), within what the user allows.

Recommending is all this does. Applying a model needs an agent that can be told one before it starts work, such
as Claude Code's `--model` and `--effort`; a hook can't change the model of a running conversation, so outside a
session Tiffin AI starts itself, a recommendation stays a recommendation.

What the user allows lives in their home folder (`~/.tiffinai/settings.json`, "routing"): the mode, the most
expensive model tier and the highest effort. A repository can only add protected paths, which make routing more
careful; it can never turn routing on, raise the ceiling or name a model.
"""

from __future__ import annotations

import re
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
        "codex -m <model> -c model_reasoning_effort=<level>",
        "-m and -c checked against codex --help 0.179.0 on 2026-12-19; the effort key and the model names from OpenAI's docs; not signed in, so not run",
        "codex",
    ),
    # Which models a Copilot or OpenCode account has depends on the account: name them with
    # `tiffinai labs routing set model.copilot.standard <model>`. Until then only the effort is given.
    "copilot": Agent(
        "copilot", "GitHub Copilot CLI", {},
        ("minimal", "low", "medium", "high", "xhigh", "max"),
        "copilot --model <model> --reasoning-effort <level> -i <task>",
        "copilot --help 1.0.129, 2026-12-19; not signed in, so not run",
        "copilot",
    ),
    "opencode": Agent(
        "opencode", "OpenCode", {},
        (),  # its interactive start takes no effort; `opencode run --variant` does
        "opencode -m <provider/model> --prompt <task>",
        "opencode --help 1.19.6, 2026-12-19; not signed in, so not run",
        "opencode",
    ),
}
MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/:#@-]{0,99}")


@dataclass
class Limits:
    """What the user allows. Read from their home folder only."""

    mode: str = DEFAULT_MODE
    max_model: str = "maximum"  # a tier
    max_effort: str = "max"
    protected: list[str] = field(default_factory=lambda: list(DEFAULT_PROTECTED))
    budget_daily: float | None = None  # USD at API list prices, for sessions Tiffin AI starts; None: no budget
    budget_monthly: float | None = None
    learning: bool = True  # recommend higher for tiers that kept failing here (never lower)
    models: dict = field(default_factory=dict)  # agent -> tier -> model name, the user's own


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
    selected_model: str | None = None, selected_effort: str | None = None, learned: dict | None = None,
) -> Recommendation:
    """``learned``: from ``learned_steps``, complexity tier -> (model tier, why), for tiers whose recommendation
    kept failing in this project. It only ever raises a recommendation."""
    limits = limits or Limits()
    spec = AGENTS.get(agent)
    tier, effort = NEEDS[assessment.tier]
    learned_note = ""
    if learned and limits.learning and tier and assessment.tier in learned:
        raised, why = learned[assessment.tier]
        if MODEL_TIERS.index(raised) > MODEL_TIERS.index(tier):
            tier, learned_note = raised, why
    notes = []
    if limits.mode == "locked":
        tier, effort = None, None
        notes.append("Routing is locked: your selection is kept.")
    elif assessment.asked_model:
        tier, effort = None, None
        notes.append(f"The task asks for {assessment.asked_model}: your selection is kept.")
    elif tier is None:
        notes.append(
            "Sensitive work: your selection is kept." if assessment.tier == "critical" else "Not enough to go on: your selection is kept."
        )
    if learned_note and limits.mode != "locked":
        notes.append(learned_note)
    capped = False
    if tier is not None:
        tier, capped_model = _clamp(tier, limits.max_model, MODEL_TIERS)
        effort, capped_effort = _clamp(effort, limits.max_effort, EFFORTS)
        capped = capped_model or capped_effort
        if capped:
            notes.append(f"Lowered to your ceiling ({limits.max_model}, {limits.max_effort} effort).")
    if spec is None:
        notes.append(f"Tiffin AI doesn't know how to give {agent} a model: the tier is advice only.")
    model = ((limits.models.get(agent) or {}).get(tier) or spec.models.get(tier)) if spec and tier else None
    if spec and tier and not model:
        notes.append(f"No {tier} model is named for {spec.label}: set one with `tiffinai labs routing set model.{agent}.{tier} <model>`. Only the effort is given.")
    effort_value = effort_for(spec, effort) if spec and effort else None
    if agent == "copilot" and not model and effort_value:
        effort_value = None  # its "auto" model refuses an effort (checked, Copilot CLI 1.0.129)
    if spec and effort and effort_value is None:
        notes.append(f"{spec.label} takes no effort when it starts: {effort} effort is advice only.")
    elif spec and effort and effort_value != effort:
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
        for key in ("budget_daily", "budget_monthly"):
            if isinstance(mine.get(key), (int, float)) and not isinstance(mine.get(key), bool) and mine[key] >= 0:
                setattr(limits, key, float(mine[key]))
        if isinstance(mine.get("learning"), bool):
            limits.learning = mine["learning"]
        models = mine.get("models")
        if isinstance(models, dict):
            limits.models = {
                a: {k: v for k, v in tiers.items() if k in MODEL_TIERS and isinstance(v, str) and MODEL_NAME.fullmatch(v)}
                for a, tiers in models.items() if a in AGENTS and isinstance(tiers, dict)
            }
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

    allowed = {"mode": MODES, "max_model": MODEL_TIERS, "max_effort": EFFORTS, "learning": ("on", "off")}
    stored: object = value
    if key.startswith("model."):
        _, agent, tier = (key.split(".") + ["", ""])[:3]
        if agent not in AGENTS or tier not in MODEL_TIERS:
            raise ValueError(f"Use model.<agent>.<tier>: agents {', '.join(AGENTS)}; tiers {', '.join(MODEL_TIERS)}.")
        if value != "off" and not MODEL_NAME.fullmatch(value):
            raise ValueError("A model name is letters, digits and . _ / : # @ -, at most 100 characters.")
        path = own_file(home)
        current = _load(path).get("routing")
        current = current if isinstance(current, dict) else {}
        models = current.get("models") if isinstance(current.get("models"), dict) else {}
        tiers = dict(models.get(agent) or {})
        if value == "off":
            tiers.pop(tier, None)
        else:
            tiers[tier] = value
        _set(path, "routing", {**current, "models": {**models, agent: tiers}})
        return
    if key in ("budget_daily", "budget_monthly"):
        if value in ("off", "none"):
            stored = None
        else:
            try:
                stored = float(value)
            except ValueError:
                raise ValueError(f"{key} takes an amount in US dollars, such as 5, or off.") from None
            if stored < 0:
                raise ValueError(f"{key} can't be negative.")
    elif key not in allowed or value not in allowed[key]:
        raise ValueError(f"{key} takes one of: {', '.join(allowed.get(key, ())) or 'mode, max_model, max_effort, learning, budget_daily, budget_monthly'}")
    elif key == "learning":
        stored = value == "on"
    path = own_file(home)
    current = _load(path).get("routing")
    _set(path, "routing", {**(current if isinstance(current, dict) else {}), key: stored})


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

    extra = _outcomes_and_spend(project)
    path = project.cache_dir / RECORDS
    if not path.exists():
        return {"days": days, "prompts": 0, "tiers": {}, "recommended": {}, "risks": {}, **extra}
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
    return {"days": days, "prompts": len(rows), "tiers": tiers, "recommended": recommended, "risks": risks, **extra}


def _outcomes_and_spend(project) -> dict:
    import datetime as dt

    rows = outcome_rows(project)
    outcomes: dict[str, dict[str, int]] = {}
    for complexity, model_tier, outcome, escalated in rows:
        key = f"{complexity} on {model_tier}"
        outcomes.setdefault(key, {})
        outcomes[key][outcome] = outcomes[key].get(outcome, 0) + 1
        if escalated:
            outcomes[key]["tried again higher"] = outcomes[key].get("tried again higher", 0) + 1
    today = dt.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    limits = read_limits()
    return {
        "outcomes": outcomes,
        "learned": {k: v[1] for k, v in learned_steps(rows).items()} if limits.learning else {},
        "spend": {"today": spent_since(today.timestamp()), "month": spent_since(today.replace(day=1).timestamp()),
                  "budget_daily": limits.budget_daily, "budget_monthly": limits.budget_monthly},
    }


def report_text(data: dict) -> str:
    lines = []
    if not data["prompts"]:
        lines.append(
            f"No prompts recorded in the last {data['days']} days. Routing records prompts only in shadow or advisory mode: "
            "`tiffinai labs routing set mode shadow`."
        )
    else:
        lines += [f"Routing in the last {data['days']} days: {data['prompts']} prompts. Recommendations only; no model was changed.", ""]
    for title, key in (("Complexity", "tiers"), ("Recommended model tier", "recommended"), ("Sensitive", "risks")):
        if data[key]:
            lines.append(f"  {title}: " + ", ".join(f"{k} {v}" for k, v in sorted(data[key].items(), key=lambda kv: -kv[1])))
    if data.get("outcomes"):
        lines += ["", "Requests in sessions Tiffin AI started, as your check judged them:"]
        for key, counts in sorted(data["outcomes"].items()):
            lines.append(f"  {key}: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1])))
    for why in (data.get("learned") or {}).values():
        lines.append(f"  Learned: {why}")
    spend = data.get("spend") or {}
    if spend:
        def money(v):
            return f"${v:.2f}"
        budget = lambda b: f" of {money(b)}" if b is not None else ""  # noqa: E731
        lines += ["", f"Sessions Tiffin AI started cost {money(spend['today'])}{budget(spend['budget_daily'])} today and "
                  f"{money(spend['month'])}{budget(spend['budget_monthly'])} this month, at API list prices: an estimate, "
                  "and on a subscription not what you pay."]
    lines += ["", "Which model actually ran, and what it cost, is in `tiffinai labs report` and `tiffinai labs savings`."]
    return "\n".join(lines)


def forget(project) -> None:
    (project.cache_dir / RECORDS).unlink(missing_ok=True)


# --- what happened, and what it teaches ---------------------------------------------------------------------
# For each request in a session Tiffin AI started: the complexity, the model tier it ran on, whether the user's
# check passed, why not, and whether it was tried again higher. Categories and counts only, in this project.

OUTCOMES = ("passed", "agent", "environment", "permission", "flaky", "cancelled", "provider", "unchecked")
MIN_EVIDENCE = 8  # requests of one kind before what they show counts
RAISE_AT = 0.5  # the share that had to be tried again higher, or failed the check, before recommending higher


def record_outcome(project, complexity: str, model_tier: str | None, outcome: str, escalated: bool, cost: float | None) -> None:
    import time

    db = _records(project)
    try:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS outcomes (ts INTEGER, complexity TEXT, model_tier TEXT, outcome TEXT, escalated INTEGER, cost REAL)")
            db.execute("INSERT INTO outcomes VALUES (?, ?, ?, ?, ?, ?)", (int(time.time()), complexity, model_tier or "keep", outcome, int(escalated), cost))
    finally:
        db.close()


def outcome_rows(project) -> list[tuple]:
    path = project.cache_dir / RECORDS
    if not path.exists():
        return []
    db = _records(project)
    try:
        db.execute("CREATE TABLE IF NOT EXISTS outcomes (ts INTEGER, complexity TEXT, model_tier TEXT, outcome TEXT, escalated INTEGER, cost REAL)")
        return db.execute("SELECT complexity, model_tier, outcome, escalated FROM outcomes").fetchall()
    finally:
        db.close()


def learned_steps(rows: list[tuple]) -> dict[str, tuple[str, str]]:
    """Complexity tiers whose recommended model kept falling short here: complexity -> (one tier higher, why).

    Only requests the user's own check judged count, and only failures that were the agent's: a missing tool, a
    refused permission, a flaky test or a provider outage says nothing about the model. It needs MIN_EVIDENCE such
    requests, and it never recommends lower: a tier that did well keeps its recommendation."""
    out: dict[str, tuple[str, str]] = {}
    for complexity, (needed, _effort) in NEEDS.items():
        if needed is None:
            continue
        judged = [r for r in rows if r[0] == complexity and r[1] == needed and r[2] in ("passed", "agent")]
        short = sum(1 for r in judged if r[2] == "agent" or r[3])
        if len(judged) >= MIN_EVIDENCE and short / len(judged) >= RAISE_AT and needed != MODEL_TIERS[-1]:
            higher = MODEL_TIERS[MODEL_TIERS.index(needed) + 1]
            out[complexity] = (higher, f"Raised to {higher}: here, {short} of {len(judged)} {complexity} requests on {needed} failed your check or were tried again higher.")
    return out


def learned_for(project, limits: Limits) -> dict[str, tuple[str, str]]:
    return learned_steps(outcome_rows(project)) if limits.learning else {}


# --- what sessions Tiffin AI started cost, against your budgets ----------------------------------------------
# Kept in your home folder, for every project. At API list prices, as the agent reports them: an estimate, and on a
# subscription not what you pay. Sessions you start yourself are not counted.

SPEND = "spend.db"


def _spend_db(home: Path | None = None):
    import sqlite3

    folder = (home or Path.home()) / ".tiffinai"
    folder.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(folder / SPEND)
    db.execute("CREATE TABLE IF NOT EXISTS spend (ts INTEGER, usd REAL)")
    return db


def add_spend(usd: float, home: Path | None = None, now: float | None = None) -> None:
    import time

    if usd <= 0:
        return
    db = _spend_db(home)
    try:
        with db:
            db.execute("INSERT INTO spend VALUES (?, ?)", (int(now or time.time()), usd))
    finally:
        db.close()


def spent_since(start: float, home: Path | None = None) -> float:
    db = _spend_db(home)
    try:
        return float(db.execute("SELECT COALESCE(SUM(usd), 0) FROM spend WHERE ts >= ?", (int(start),)).fetchone()[0])
    finally:
        db.close()


def budget_left(limits: Limits, home: Path | None = None, now: float | None = None) -> list[str]:
    """Budgets already used up, as sentences; empty when there is room. Checked before each request, so a request
    already running finishes, and what it costs can take the total over."""
    import datetime as dt

    moment = dt.datetime.fromtimestamp(now) if now else dt.datetime.now()
    day = moment.replace(hour=0, minute=0, second=0, microsecond=0)
    month = day.replace(day=1)
    over = []
    for name, limit, start in (("today", limits.budget_daily, day), ("this month", limits.budget_monthly, month)):
        if limit is not None:
            used = spent_since(start.timestamp(), home)
            if used >= limit:
                over.append(f"Sessions Tiffin AI started have cost ${used:.2f} {name} at API prices, your budget is ${limit:.2f}.")
    return over
