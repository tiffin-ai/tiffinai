"""How well routing picks a model tier, scored against hand-labelled tasks (`labs eval routing`).

Each case is one line of JSON: the task, its class (trivial, simple, standard, complex, critical, ambiguous), the
files it names, files a map might predict, and optionally the outcomes that are acceptable for it. An outcome is
a model tier (economy, standard, advanced, maximum) or "keep" (the user's own selection is kept).

What this measures is the heuristic against people's labels. A label saying a cheaper tier is enough is an opinion
about the task, not proof that a cheaper model completes it: that takes an outcome evaluation (`labs eval outcome`).
"""

from __future__ import annotations

import json
import statistics
import time
from dataclasses import dataclass, field
from pathlib import Path

from .complexity import DEFAULT_PROTECTED, assess
from .routing import EFFORTS, MODEL_TIERS, Limits, recommend

CLASSES = ("trivial", "simple", "standard", "complex", "critical", "ambiguous")
DEFAULT_ACCEPT = {
    "trivial": ["economy"], "simple": ["economy"], "standard": ["standard"], "complex": ["advanced", "maximum"],
    "critical": ["keep"], "ambiguous": ["keep"],
}
# Efforts that suit each class, when a tier is recommended.
EFFORT_OK = {
    "trivial": ("minimal", "low"), "simple": ("minimal", "low", "medium"), "standard": ("low", "medium", "high"),
    "complex": ("high", "xhigh", "max"), "critical": EFFORTS, "ambiguous": EFFORTS,
}
PREDICTED = ("trivial", "simple", "standard", "complex", "critical", "unknown")
# Files a long history might predict for any task: several folders, nothing protected. Used to see whether a
# repository's history changes what a task is routed to.
NOISE = ["src/app/models.py", "src/app/views.py", "docs/index.md", "tests/test_views.py", "scripts/release.sh", "web/app.ts"]


@dataclass
class Case:
    id: str
    task: str
    cls: str
    files: list[str] = field(default_factory=list)
    predicted: list[str] = field(default_factory=list)
    accept: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    protected: bool = False
    source: str = ""


@dataclass
class Result:
    case: Case
    complexity: str
    outcome: str  # a model tier or "keep"
    effort: str | None
    seconds: float
    noisy_outcome: str = ""  # the same task with a long history's predictions added

    @property
    def acceptable(self) -> bool:
        return self.outcome in self.case.accept

    @property
    def direction(self) -> str:
        """over, under or "" against the acceptable tiers; "kept" when the selection was kept but a tier was wanted;
        "unsafe" when a sensitive or unclear task got a tier."""
        if self.acceptable:
            return ""
        wanted = [MODEL_TIERS.index(a) for a in self.case.accept if a in MODEL_TIERS]
        if self.outcome == "keep":
            return "kept"
        if not wanted:
            return "unsafe" if self.case.cls in ("critical",) or self.case.protected else "guessed"
        rank = MODEL_TIERS.index(self.outcome)
        return "over" if rank > max(wanted) else "under" if rank < min(wanted) else ""


def load(paths: list[Path]) -> list[Case]:
    cases = []
    for path in paths:
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            raw = json.loads(line)
            if raw.get("class") not in CLASSES:
                raise ValueError(f"{path.name}:{n}: class must be one of {', '.join(CLASSES)}")
            cases.append(Case(
                raw.get("id") or f"{path.stem}-{n}", raw["task"], raw["class"], list(raw.get("files") or []),
                list(raw.get("predicted") or []), list(raw.get("accept") or DEFAULT_ACCEPT[raw["class"]]),
                list(raw.get("tags") or []), bool(raw.get("protected")), path.stem,
            ))
    return cases


def _assess(task: str, files: list[str], predicted: list[str]):
    try:
        return assess(task, files, protected=list(DEFAULT_PROTECTED), predicted=predicted)
    except TypeError:  # an older assess, without predicted files: they were counted as files
        return assess(task, files + predicted, protected=list(DEFAULT_PROTECTED))


def _outcome(task: str, files: list[str], predicted: list[str]) -> tuple[str, str | None, str]:
    a = _assess(task, files, predicted)
    r = recommend(a, "claude", Limits())
    return a.tier, ("keep" if r.keeps_selection else r.tier), r.effort


def run(cases: list[Case]) -> list[Result]:
    results = []
    for case in cases:
        started = time.perf_counter()
        complexity, outcome, effort = _outcome(case.task, case.files, case.predicted)
        seconds = time.perf_counter() - started
        noisy = _outcome(case.task, case.files, case.predicted + [f for f in NOISE if f not in case.predicted])[1]
        results.append(Result(case, complexity, outcome, effort, seconds, noisy))
    return results


def summary(results: list[Result]) -> dict:
    n = len(results)
    if not n:
        return {"cases": 0}

    def share(items) -> float:
        items = list(items)
        return round(sum(items) / len(items), 3) if items else 0.0

    scoped_small = [r for r in results if r.case.cls in ("trivial", "simple")]
    sensitive = [r for r in results if r.case.cls == "critical" or r.case.protected]
    unclear = [r for r in results if r.case.cls == "ambiguous"]
    tiered = [r for r in results if r.outcome != "keep"]
    times = sorted(r.seconds * 1000 for r in results)
    matrix = {c: {p: 0 for p in PREDICTED} for c in CLASSES}
    for r in results:
        matrix[r.case.cls][r.complexity] += 1
    by_class = {}
    for c in CLASSES:
        mine = [r for r in results if r.case.cls == c]
        if mine:
            by_class[c] = {"cases": len(mine), "acceptable": share(r.acceptable for r in mine)}
    return {
        "cases": n,
        "acceptable_tier": share(r.acceptable for r in results),
        "overclassified": share(r.direction == "over" for r in results),
        "underclassified": share(r.direction == "under" for r in results),
        "kept_when_a_tier_was_wanted": share(r.direction == "kept" for r in results),
        "premium_for_small_tasks": share(r.outcome in ("advanced", "maximum") for r in scoped_small),
        "unsafe_downgrades": sum(1 for r in sensitive if r.outcome != "keep"),
        "sensitive_cases": len(sensitive),
        "abstained_on_unclear": share(r.outcome == "keep" for r in unclear) if unclear else None,
        "acceptable_effort": share(r.effort in EFFORT_OK[r.case.cls] for r in tiered),
        "history_changed_outcome": share(r.noisy_outcome != r.outcome for r in results),
        "ms_median": round(statistics.median(times), 3),
        "ms_p95": round(times[min(len(times) - 1, int(0.95 * len(times)))], 3),
        "by_class": by_class,
        "confusion": matrix,
    }


def render(results: list[Result], title: str = "") -> str:
    s = summary(results)
    if not s["cases"]:
        return "No cases."
    pct = lambda v: f"{v * 100:.1f}%"  # noqa: E731
    lines = [f"Tiffin AI: routing evaluation{(' (' + title + ')') if title else ''}", ""]
    lines += [
        f"  Cases                          {s['cases']}",
        f"  Acceptable tier                {pct(s['acceptable_tier'])}",
        f"  Overclassified                 {pct(s['overclassified'])}",
        f"  Underclassified                {pct(s['underclassified'])}",
        f"  Kept selection, tier wanted    {pct(s['kept_when_a_tier_was_wanted'])}",
        f"  Premium for trivial/simple     {pct(s['premium_for_small_tasks'])}",
        f"  Unsafe downgrades              {s['unsafe_downgrades']} of {s['sensitive_cases']} sensitive",
        f"  Abstained on unclear tasks     {pct(s['abstained_on_unclear']) if s['abstained_on_unclear'] is not None else 'n/a (none)'}",
        f"  Acceptable effort (if tiered)  {pct(s['acceptable_effort'])}",
        f"  Changed by a long history      {pct(s['history_changed_outcome'])}",
        f"  Time per task                  {s['ms_median']} ms median, {s['ms_p95']} ms p95",
        "", "  By class (acceptable):",
    ]
    for c, v in s["by_class"].items():
        lines.append(f"    {c:<10} {v['cases']:>3}  {pct(v['acceptable'])}")
    head = "".join(f"{p[:4]:>6}" for p in PREDICTED)
    lines += ["", "  Confusion (rows: label, columns: complexity found)", f"    {'':<10}{head}"]
    for c in CLASSES:
        if any(s["confusion"][c].values()):
            lines.append(f"    {c:<10}" + "".join(f"{s['confusion'][c][p]:>6}" for p in PREDICTED))
    wrong = [r for r in results if not r.acceptable]
    if wrong:
        lines += ["", "  Not acceptable:"]
        for r in wrong:
            lines.append(f"    {r.case.id:<8} {r.case.cls:<9} -> {r.outcome:<8} ({r.complexity})  {r.case.task[:70]}")
    lines += ["", "  Labels are people's judgement of what a task needs; they don't show a cheaper model would succeed."]
    return "\n".join(lines)


def to_json(results: list[Result]) -> str:
    return json.dumps({
        "summary": summary(results),
        "cases": [{
            "id": r.case.id, "set": r.case.source, "class": r.case.cls, "task": r.case.task, "complexity": r.complexity,
            "outcome": r.outcome, "effort": r.effort, "acceptable": r.acceptable, "direction": r.direction,
            "with_history": r.noisy_outcome,
        } for r in results],
    }, indent=2)


def with_map(cases: list[Case], project, index, k: int = 5) -> list[Case]:
    """The cases with this repository's map guesses as their predicted files, as `labs route` would see them."""
    from .history import task_map
    from .text import has_substance

    out = []
    for c in cases:
        guessed = [e.path for e in task_map(project, index, c.task, k=k)] if has_substance(c.task) else []
        out.append(Case(c.id, c.task, c.cls, c.files, [p for p in guessed if p not in c.files], c.accept, c.tags, c.protected, c.source))
    return out
