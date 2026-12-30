"""What a benchmark shows, for people who weren't there: `tiffinai labs bench report` and `bench export`.

``outcome.OutcomeReport`` averages the runs. This module answers the questions a reader has next:

- **Solved, partly solved, failed, or nobody's fault?** A run that ran out of time counts, with its cost, and is
  judged by the work it left. Only what says nothing about the condition is left out, and that is listed.
- **What does a solved task cost?** Everything a condition spent, failures included, over the runs that solved their
  task. Cheaper runs that solve less are no saving, so a task that was never solved is endlessly dear, not left out.
- **Did it solve fewer?** The guardrail has three answers, and with few tasks the honest one is "not shown".
- **What will the next benchmark cost?** From runs already made with the same model, never from a guess.

Ranges come from drawing the tasks again, within each repo (a paired bootstrap, fixed seed). ``export`` writes it
all to a folder that can be published: no name, path or account detail of this computer.
"""

from __future__ import annotations

import csv
import getpass
import html
import io
import json
import math
import random
import re
import statistics
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from . import prices
from .outcome import (
    CONDITIONS, COUNTED_FAILURES, MIN_TASKS_FOR_RANGE, OutcomeReport, RunResult, parse_stream, past_costs, spreadsheet_safe,
)
from .project import Project, run_git

MARGIN = 0.10  # solving this much less, in share of tasks, is a material decline
DRAWS = 2000
Range = tuple[float, float]


# --- the runs ------------------------------------------------------------------------------------------


@dataclass
class Done:
    """One task under one condition, all its repeats together."""

    repo: str
    hash: str
    runs: list[RunResult]
    classes: list[str]

    @property
    def solved(self) -> int:
        return self.classes.count("solved")

    @property
    def spent(self) -> float:
        return sum(r.cost_usd or 0.0 for r in self.runs)

    def mean(self, value: Callable[[RunResult], float]) -> float:
        return statistics.fmean(value(r) for r in self.runs)


def outcome_of(run: RunResult, passing: list[int]) -> str:
    """solved, partial, failed or infrastructure. ``passing``: how many of the task's tests pass before and after the
    real change. Partial: more pass than before, but not all."""
    if not run.counts:
        return "infrastructure"
    if run.tests_passed:
        return "solved"
    if len(passing) == 2 and run.tests_ok is not None and passing[0] < run.tests_ok < passing[1]:
        return "partial"
    return "failed"


def fill_in(report: OutcomeReport) -> OutcomeReport:
    """Read from the transcripts what an older version didn't record: requests, hook time, the largest prompt."""
    for case in report.cases:
        for run in case.runs.values():
            path = Path(run.transcript) if run.transcript else None
            if run.requests or not path or not path.is_file():
                continue
            stats = parse_stream(path.read_text(encoding="utf-8", errors="replace"), path.parent, run.tool_tokens)
            for name in ("requests", "retries", "thinking_tokens", "peak_context", "context_window", "cold_start", "added_usd"):
                setattr(run, name, getattr(stats, name))
            run.hook_seconds = round(stats.hook_seconds, 1)
    return report


def done(reports: dict[str, OutcomeReport], condition: str) -> list[Done]:
    """The tasks every condition has a counting run of, so that conditions are compared on the same tasks."""
    out: dict[tuple[str, str], Done] = {}
    for repo, report in reports.items():
        passing = {t.hash: t.passing for t in report.tasks}
        for case in report.paired():
            entry = out.setdefault((repo, case.hash), Done(repo, case.hash, [], []))
            run = case.runs[condition]
            entry.runs.append(run)
            entry.classes.append(outcome_of(run, passing.get(case.hash, [])))
    return list(out.values())


# --- numbers ---------------------------------------------------------------------------------------------


def _strata(tasks: list[Done]) -> list[list[int]]:
    """The numbers of each repo's tasks; or all in one, if a repo has too few to draw from: one task drawn again is
    the same task, and a range of nothing."""
    by_repo: dict[str, list[int]] = {}
    for i, t in enumerate(tasks):
        by_repo.setdefault(t.repo, []).append(i)
    return list(by_repo.values()) if all(len(s) >= MIN_TASKS_FOR_RANGE for s in by_repo.values()) else [list(range(len(tasks)))]


def drawn_range(tasks: list[Done], value: Callable[[list[int]], float | None]) -> Range | None:
    """The 95% range of ``value`` (given the numbers of the tasks drawn) when tasks like these are drawn again, from
    each repo where there are enough. None with too few tasks, or if ``value`` often has no answer."""
    if len(tasks) < MIN_TASKS_FOR_RANGE:
        return None
    strata, rng = _strata(tasks), random.Random(0)
    draws = [value([i for s in strata for i in rng.choices(s, k=len(s))]) for _ in range(DRAWS)]
    known = sorted(d for d in draws if d is not None)
    if len(known) < 0.95 * DRAWS:
        return None
    return known[int(0.025 * len(known))], known[min(len(known) - 1, int(0.975 * len(known)))]


def share_range(share: float, n: int) -> Range:
    """The 95% range of a share seen in ``n`` tasks (Wilson). Repeats of a task are not new tasks, so they don't
    narrow it, and 5 of 5 doesn't come out as certain."""
    z = 1.96
    middle, spread = share + z * z / (2 * n), z * math.sqrt(share * (1 - share) / n + z * z / (4 * n * n))
    return max(0.0, (middle - spread) / (1 + z * z / n)), min(1.0, (middle + spread) / (1 + z * z / n))


def _per_solved(tasks: list[Done], picked: Iterable[int]) -> float:
    """Without a solved one, there is no price at which this condition solves a task."""
    chosen = [tasks[i] for i in picked]
    solved = sum(t.solved for t in chosen)
    return sum(t.spent for t in chosen) / solved if solved else math.inf


def _median_per_solved(tasks: list[Done], picked: Iterable[int]) -> float:
    """The middle task's cost per solved run. Endless if half of the tasks were never solved."""
    costs = sorted(tasks[i].spent / tasks[i].solved if tasks[i].solved else math.inf for i in picked)
    if not costs:
        return math.inf
    low, high = costs[(len(costs) - 1) // 2], costs[len(costs) // 2]
    return high if math.isinf(high) else (low + high) / 2


def quartiles(values: list[float]) -> tuple[float, float, float]:
    if len(values) < 2:
        return (values[0],) * 3 if values else (0.0,) * 3
    low, middle, high = statistics.quantiles(values, n=4, method="inclusive")
    return low, middle, high


SPREADS: dict[str, tuple[str, Callable[[RunResult], float]]] = {
    "cost_usd": ("cost of a run", lambda r: r.cost_usd or 0.0),
    "tokens": ("tokens, cache included", lambda r: r.tokens),
    "seconds": ("time", lambda r: r.seconds),
    "requests": ("requests to the model", lambda r: r.requests),
    "peak_context": ("largest prompt, tokens", lambda r: r.peak_context),
}


def arm(reports: dict[str, OutcomeReport], condition: str) -> dict:
    """One condition: how its runs ended, what it spent, and what a solved task cost."""
    tasks = done(reports, condition)
    runs = [r for t in tasks for r in t.runs]
    classes = [c for t in tasks for c in t.classes]
    every = [c.runs[condition] for rep in reports.values() for c in rep.cases if condition in c.runs]
    dropped = [d["run"] for rep in reports.values() for d in rep.discarded if d["run"].condition == condition]
    share = statistics.fmean(t.solved / len(t.runs) for t in tasks) if tasks else 0.0
    everything = range(len(tasks))
    priced = all(r.cost_usd is not None for r in runs)  # a cost nobody knows is not a cost of nothing
    suites = [r.suite_passed for r in runs if r.suite_passed is not None]
    return {
        "condition": condition, "label": CONDITIONS[condition].label, "tasks": len(tasks), "runs": len(runs),
        **{k: classes.count(k) for k in ("solved", "partial", "failed")},
        "solved_share": share, "solved_range": share_range(share, len(tasks)) if tasks else None,
        "spent_usd": sum(t.spent for t in tasks), "spent_everything_usd": sum(r.cost_usd or 0.0 for r in every + dropped),
        "per_solved_usd": _per_solved(tasks, everything) if priced else None,
        "per_solved_range": drawn_range(tasks, lambda p: _per_solved(tasks, p)) if priced else None,
        "median_per_solved_usd": _median_per_solved(tasks, everything) if priced else None,
        "median_per_solved_range": drawn_range(tasks, lambda p: _median_per_solved(tasks, p)) if priced else None,
        "spread": {k: quartiles([value(r) for r in runs]) for k, (_label, value) in SPREADS.items()},
        "median_range": {
            k: drawn_range(tasks, lambda p, v=value: statistics.median(v(r) for i in p for r in tasks[i].runs)) for k, (_label, value) in SPREADS.items()
        },
        "suite_passed": sum(suites), "suite_run": len(suites),
        "stopped": {k: n for k in COUNTED_FAILURES if (n := sum(r.error_type == k for r in runs))}
        | {k: n for k, name in (("turn limit", "error_max_turns"), ("cost cap", "error_max_budget_usd")) if (n := sum(r.subtype == name for r in runs))},
        "left_out": len(every) - len(runs), "done_again": len(dropped),
        "unknown_cost": sum(r.cost_usd is None for r in runs), "estimated_cost": sum(r.cost_estimated for r in runs),
        "hook_seconds": statistics.fmean(r.hook_seconds for r in runs) if runs else 0.0,
        "added_tokens": statistics.fmean(r.context_tokens for r in runs) if runs else 0.0,
        "tool_tokens": max((r.tool_tokens for r in runs), default=0),
        "added_usd": statistics.fmean(r.added_usd for r in runs) if runs else 0.0,
        "index_bytes": max((r.index_bytes for r in runs), default=0),
        "cold_starts": sum(r.cold_start for r in runs),
    }


def against(reports: dict[str, OutcomeReport], base: str, name: str) -> dict:
    """``name`` compared with ``base`` on the same tasks: each task's difference, the ranges, and the guardrail."""
    before, after = done(reports, base), done(reports, name)
    n = len(before)
    if not n:
        return {"tasks": 0, "guardrail": "not shown", "deltas": []}

    def solved_more(picked: Iterable[int]) -> float:
        return statistics.fmean(after[i].solved / len(after[i].runs) - before[i].solved / len(before[i].runs) for i in picked)

    priced = all(r.cost_usd is not None for t in (*before, *after) for r in t.runs)

    def dearer(picked: Iterable[int]) -> float | None:
        picked = list(picked)
        a, b = _per_solved(before, picked), _per_solved(after, picked)
        return b / a - 1 if priced and a and not math.isinf(a) else None

    solved, solved_range = solved_more(range(n)), drawn_range(before, solved_more)
    alike = all(solved_more([i]) == 0 for i in range(n))
    # Drawing again from tasks that all came out alike can't show a rare difference: 3/n is what n tasks can miss.
    low, high = (-3 / n, 3 / n) if alike else solved_range or (-1.0, 1.0)
    if high < 0:
        guardrail = "broken"
    elif low >= -MARGIN and n * MARGIN >= 3:
        guardrail = "held"
    else:
        guardrail = "not shown"
    return {
        "base": base, "condition": name, "tasks": n, "guardrail": guardrail, "solved": solved, "solved_range": (max(-1.0, low), min(1.0, high)),
        "per_solved": dearer(range(n)), "per_solved_range": drawn_range(before, dearer),
        "deltas": [
            {
                "repo": b.repo, "commit": b.hash, "solved": [b.solved, a.solved], "of": [len(b.runs), len(a.runs)],
                **{k: a.mean(value) - b.mean(value) for k, (_label, value) in SPREADS.items()},
                "cost": [b.mean(SPREADS["cost_usd"][1]), a.mean(SPREADS["cost_usd"][1])],
            }
            for b, a in zip(before, after)
        ],
    }


# --- as text ---------------------------------------------------------------------------------------------


def _usd(v: float | None) -> str:
    return "unknown" if v is None else "never" if math.isinf(v) else f"${v:.3f}"


def _range(r: Range | None, show: Callable[[float], str]) -> str:
    if not r:
        return "(no range: too few tasks, or a cost is unknown)"
    return f"({show(r[0])} or more)" if math.isinf(r[1]) else f"({show(r[0])} to {show(r[1])})"


def _points(v: float) -> str:
    return f"{100 * v:+.0f} pts"


def _percent(v: float) -> str:
    return "never" if math.isinf(v) else f"{100 * v:+.0f}%"


SHOW: dict[str, Callable[[float], str]] = {"cost_usd": lambda v: f"${v:.3f}", "seconds": lambda v: f"{v:.0f}s"}
GUARDRAIL = {
    "held": "held: solving {margin} fewer tasks than the baseline is ruled out",
    "broken": "BROKEN: it solved clearly fewer",
    "not shown": "not shown: this can't rule out that it solves {margin} fewer tasks. That takes at least {need} tasks",
}


def _delta_lines(c: dict) -> list[str]:
    """Each task under both conditions: one that decides the result alone should be seen to."""
    lines = [f"  {'task':34}{'solved':>13}{'cost':>19}{'time':>8}{'tokens':>12}"]
    for d in c["deltas"]:
        solved = f"{d['solved'][0]}/{d['of'][0]} > {d['solved'][1]}/{d['of'][1]}"
        cost = f"${d['cost'][0]:.3f} > ${d['cost'][1]:.3f}"
        lines.append(f"  {(d['repo'] + ' ' + d['commit'][:9])[:33]:34}{solved:>13}{cost:>19}{d['seconds']:>+7.0f}s{d['tokens']:>+12,.0f}")
    return lines


def render_study(reports: dict[str, OutcomeReport]) -> str:
    """Everything counted, for reports that ``fill_in`` has seen and that can be added up (see ``bench.differences``)."""
    names = next(iter(reports.values())).conditions
    arms = [arm(reports, n) for n in names]
    lines = ["With every run that counts, failures included:", ""]
    for a in arms:
        lines.append(f"{a['label']}: {a['solved']} of {a['runs']} runs solved, {a['partial']} partly, {a['failed']} failed, on {a['tasks']} tasks")
        if not a["runs"]:
            continue
        low, high = a["solved_range"]
        lines.append(f"  {'solved':26}{a['solved_share']:>9.0%}   ({low:.0%} to {high:.0%})")
        lines.append(f"  {'cost per solved task':26}{_usd(a['per_solved_usd']):>9}   {_range(a['per_solved_range'], _usd)}")
        lines.append(f"  {'spent, failures included':26}{_usd(a['spent_usd']):>9}   " + (
            f"${a['spent_everything_usd']:.3f} with the {a['left_out'] + a['done_again']} runs left out" if a["left_out"] + a["done_again"] else "no run was left out"))
        for key, (label, _value) in SPREADS.items():
            q1, middle, q3 = a["spread"][key]
            show = SHOW.get(key, lambda v: f"{v:,.0f}")
            lines.append(f"  {'median ' + label:26}{show(middle):>9}   half of them {show(q1)} to {show(q3)}")
        if a["suite_run"]:
            lines.append(f"  {'whole test suite passes':26}{a['suite_passed']}/{a['suite_run']}".ljust(37))
        if CONDITIONS[a["condition"]].tiffin:
            lines.append(
                f"  Tiffin AI's part: its hooks said {a['added_tokens']:,.0f} tokens a run"
                + (f", its tools add {a['tool_tokens']:,} to every request" if a["tool_tokens"] else ", its tools not counted")
                + f" (together about ${a['added_usd']:.3f} of the cost); "
                f"{a['hook_seconds']:.1f}s of its time" + (f", {a['index_bytes'] / 1e6:.1f} MB on disk" if a["index_bytes"] else "")
            )
        notes = [f"{n} x {k.replace('_', ' ')}" for k, n in a["stopped"].items()]
        notes += [f"{a['estimated_cost']} costs estimated, about 7% too low"] if a["estimated_cost"] else []
        notes += [f"{a['unknown_cost']} costs unknown, counted as nothing"] if a["unknown_cost"] else []
        notes += [f"{a['cold_starts']} started with an empty prompt cache, which costs more"] if a["cold_starts"] else []
        lines += [f"  Note: {'; '.join(notes)}."] if notes else []
        lines.append("")
    for name in names[1:]:
        c = against(reports, names[0], name)
        if not c["tasks"]:
            continue
        lines.append(f"{CONDITIONS[name].label} against {CONDITIONS[names[0]].label}, task by task:")
        lines.append(f"  {'solved':26}{_points(c['solved']):>9}   {_range(c['solved_range'], _points)}")
        if c["per_solved"] is not None:
            lines.append(f"  {'cost per solved task':26}{_percent(c['per_solved']):>9}   {_range(c['per_solved_range'], _percent)}")
        cheaper = sum(d["cost_usd"] < 0 for d in c["deltas"])
        lines.append(f"  {'cheaper on':26}{str(cheaper) + '/' + str(c['tasks']):>9} tasks")
        lines += _delta_lines(c)
        lines.append("  Guardrail " + GUARDRAIL[c["guardrail"]].format(margin=f"{MARGIN:.0%}", need=math.ceil(3 / MARGIN)) + ".")
        lines.append("")
    lines.append(f"Costs are Claude Code's own figures at list prices (last checked {prices.CHECKED}), not a bill.")
    return "\n".join(lines)


# --- before a run ------------------------------------------------------------------------------------------


@dataclass
class Planned:
    """Runs about to be made on one repo, with their own settings: resumed benchmarks can differ in them."""

    project: Project
    runs: int
    model: str
    max_usd: float | None = None


@dataclass
class Estimate:
    typical: float | None  # dollars for all runs. None: nothing to go by
    high: float | None
    ceiling: float | None  # what the limits allow. None: there is no limit
    dearest: float  # what one dear run costs
    basis: str

    def render(self) -> str:
        said = f"About ${self.typical:.2f}, or ${self.high:.2f} if they are all dear ones: {self.basis}." if self.typical is not None else self.basis
        return said + (f" The limits allow ${self.ceiling:.2f}." if self.ceiling is not None else " There is no spending limit: see --max-spend.")


def estimate(plans: list[Planned], others: list[Project], max_spend: float | None) -> Estimate:
    """What runs would cost, from those already made with the same model: on the same repo, or else on the ``others``."""
    typical = high = dearest = 0.0
    own = borrowed = 0
    unknown = []
    for plan in plans:
        if not plan.runs:
            continue
        costs = past_costs(plan.project, plan.model, evals=1000)
        own += len(costs)
        if not costs:
            costs = [c for p in others for c in past_costs(p, plan.model, evals=1000)]
            borrowed += plan.runs
        if not costs:
            unknown.append(plan.model)
            dearest = max(dearest, plan.max_usd or 0.0)
            continue
        dear = statistics.quantiles(costs, n=20)[-1] if len(costs) > 1 else costs[0]
        dear = min(dear, plan.max_usd or dear)
        typical += plan.runs * min(statistics.fmean(costs), dear)
        high += plan.runs * dear
        dearest = max(dearest, dear)
    capped = all(p.max_usd for p in plans if p.runs)
    limits = [v for v in (sum(p.runs * p.max_usd for p in plans if p.runs) if capped else None, max_spend) if v is not None]
    ceiling = min(limits) if limits else None
    if unknown:
        basis = f"No run with {' or '.join(sorted(set(unknown)))} has been made here, so nothing says what it would cost. Two tasks, once each, would tell."
        return Estimate(None, None, ceiling, dearest, basis)
    if not own:
        basis = "no run on these repos yet, so this is from earlier runs with the same model on others"
    else:
        basis = f"from {own} earlier runs with the same model on these repos" + (f"; for {borrowed} of the runs, from other repos" if borrowed else "")
    if ceiling is not None:
        high = min(high, ceiling)
    return Estimate(min(typical, high), high, ceiling, dearest, basis)


# --- a folder to publish -----------------------------------------------------------------------------------

COLUMNS = (
    "task_id", "repo", "base_commit", "arm", "replicate", "model", "model_version", "success", "tests_passed", "input_tokens", "output_tokens",
    "cached_tokens", "api_cost_usd", "tiffin_overhead_usd", "total_cost_usd", "elapsed_seconds", "llm_calls", "tool_calls", "error_type", "trace_path",
    # and more than the plan asked for:
    "outcome", "tests_before", "tests_after", "whole_suite_passed", "cache_write_tokens", "thinking_tokens", "peak_context_tokens", "retries",
    "tiffin_tokens", "hook_seconds", "rules_broken", "cost_estimated", "cold_start", "started", "tiffinai_version", "counted",
)
# What of a transcript is about the run. Anything else is about this computer or its account, or may be: a field that a
# new version of Claude Code adds stays out until somebody has looked at it.
PUBLIC_FIELDS = {
    "system": (
        "type", "subtype", "cwd", "model", "claude_code_version", "mcp_servers", "tools", "permissionMode", "hook_id", "hook_name", "hook_event",
        "output", "stdout", "stderr", "exit_code", "outcome", "written_at", "estimated_tokens", "estimated_tokens_delta", "attempt", "error_status",
    ),
    "assistant": ("type", "message", "written_at"),
    "user": ("type", "message", "written_at"),
    "result": (
        "type", "subtype", "is_error", "api_error_status", "num_turns", "result", "usage", "modelUsage", "total_cost_usd", "duration_ms", "duration_api_ms",
        "permission_denials", "stop_reason", "terminal_reason",
    ),
}
PRIVATE_FIELDS = frozenset({"limit_resets", "container", "service_tier", "inference_geo"})  # wherever they are
ORDINARY = 6  # a name of one word shorter than this may be a word of the code, such as max or root
# Names that computers give their users. They say nothing about a person, and code is full of them.
MACHINE_NAMES = frozenset({"runner", "ubuntu", "debian", "docker", "vagrant", "jenkins", "azureuser", "administrator", "default", "developer", "windows"})


class Leak(RuntimeError):
    """Something of this computer would have been published."""


class Cleaner:
    """Takes this computer's folders and its user's names out of text, however they are written: with either slash,
    escaped, in a URL, or as Claude Code names a project's folder."""

    _GAP = r"(?:\\+s[+*]?|%20|[\W_]){1,6}"  # between the words of a name: a space, "\\ ", "%20", "\\s"
    _SLASH = r"(?:\\{1,8}|/{1,2}|%5C|%2F)"

    def __init__(self, extra: Iterable[str] = ()) -> None:
        home, temp = Path.home(), Path(tempfile.gettempdir())
        names = {n.strip() for n in (home.name, getpass.getuser(), *extra) if len(n.strip()) > 2}
        names |= {n.split("@")[0] for n in names if "@" in n}
        self.names = {n for n in names if (len(n) >= ORDINARY or not n.isalpha()) and n.lower() not in MACHINE_NAMES}
        self.ordinary = sorted(names - self.names)  # only taken out of folders: elsewhere it can't be told from code
        folders = [(p, mark) for path, mark in ((temp, "<temp>"), (home, "<home>")) for p in dict.fromkeys((str(path), str(path.resolve())))]
        forms = [(form, mark) for path, mark in sorted(folders, key=lambda f: -len(f[0])) for form in self._forms(path)]
        self._swaps = [(re.compile(rf"(?<![A-Za-z0-9_.-]){form}(?![A-Za-z0-9_]|\.[A-Za-z0-9])", re.IGNORECASE), mark) for form, mark in forms]
        # One plain word only on its own: Cooper is a name, cooperation isn't. Anything else is a name wherever it is.
        find = [rf"(?<![A-Za-z]){n}(?![A-Za-z])" if n.isalpha() else self._words(n) for n in sorted(self.names, key=len, reverse=True)]
        self._name = re.compile("|".join(find) or r"(?!)", re.IGNORECASE)
        self._swaps.append((self._name, "<user>"))
        short = [re.sub(r"[^A-Za-z0-9]", "", n)[:6] for n in names if len(n) > 6]  # as Windows shortens a folder: JANERO~1
        self._short = re.compile("|".join(rf"{re.escape(n)}~\d" for n in short) or r"(?!)", re.IGNORECASE)

    def _words(self, name: str) -> str:
        return self._GAP.join(re.escape(w) for w in re.split(r"\s+", name))

    def _forms(self, path: str) -> list[str]:
        first, *rest = [p for p in re.split(r"[\\/]", path) if p] or [""]
        if re.fullmatch(r"[A-Za-z]:", first):
            start = rf"(?:{first[0]}(?::|%3A)|/(?:mnt/)?{first[0]})"
        else:
            start = "/" + re.escape(first)
        dashes = re.sub(r"[^A-Za-z0-9]", "-", path)
        return [self._SLASH.join([start, *(self._words(p) for p in rest)]), re.escape(dashes)] if rest else [start]

    def text(self, text: str) -> str:
        for find, mark in self._swaps:
            text = find.sub(mark, text)
        return text

    def value(self, value):
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, list):
            return [self.value(v) for v in value]
        if isinstance(value, dict):
            return {k: self.value(v) for k, v in value.items() if k not in PRIVATE_FIELDS}
        return value

    def transcript(self, text: str) -> str:
        out = []
        for line in text.splitlines():
            try:
                message = json.loads(line)
            except ValueError:
                continue  # not a message: half a line of a run that was stopped
            fields = PUBLIC_FIELDS.get(message.get("type")) if isinstance(message, dict) else None
            if fields:
                out.append(json.dumps(self.value({k: message[k] for k in fields if k in message}), ensure_ascii=False))
        return "\n".join(out) + "\n"

    def check(self, folder: Path) -> None:
        """Raise if a name or folder is still in any file, however it got there."""
        for path in sorted(p for p in folder.rglob("*") if p.is_file()):
            for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if found := self._name.search(line) or self._short.search(line):
                    raise Leak(f"{path.name}:{n} still has {found[0]!r} in it. Nothing should be published from {folder}.")


def rows(reports: dict[str, OutcomeReport], bases: dict[str, str], traces: dict[int, str]) -> list[dict]:
    """One row per run: ``COLUMNS``. ``bases``: task commit -> the commit the agent started from."""
    out = []
    for repo, report in reports.items():
        passing = {t.hash: t.passing for t in report.tasks}
        entries = [(c.hash, c.trial, r) for c in report.cases for r in c.runs.values()]
        entries += [(d["hash"], d["trial"], d["run"]) for d in report.discarded]
        used = {id(r) for c in report.paired() for r in c.runs.values()}  # what the tables are made of
        for commit, trial, r in entries:
            before = passing.get(commit) or [None, None]
            u = r.usage
            prompt = sum(u.get(k, 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
            result = outcome_of(r, passing.get(commit, []))
            out.append(dict(zip(COLUMNS, (
                f"{repo}-{commit[:9]}", repo, bases.get(commit, ""), r.condition, trial, r.model, f"Claude Code {r.agent_version}", result == "solved",
                r.tests_ok, prompt, u.get("output_tokens", 0), u.get("cache_read_input_tokens", 0), r.cost_usd, round(r.added_usd, 5), r.cost_usd,
                r.seconds, r.requests, r.calls, r.error_type or (r.subtype if r.subtype.startswith("error") else ""), traces.get(id(r), ""),
                result, *before, r.suite_passed, u.get("cache_creation_input_tokens", 0), r.thinking_tokens, r.peak_context, r.retries,
                r.context_tokens, r.hook_seconds, len(r.violations), r.cost_estimated, r.cold_start, r.started, report.version,
                id(r) in used,
            ))))
    return out


def export(suite: list, reports: dict[str, OutcomeReport], projects: dict[str, Project], folder: Path, extra_names: Iterable[str] = ()) -> tuple[list[str], list[str]]:
    """Write the benchmark to ``folder``, which must be new or empty. Returns what was written, and names of the user
    that were only taken out of folders, as they are ordinary words."""
    if folder.exists() and any(folder.iterdir()):
        raise ValueError(f"{folder} is not empty. Choose a new folder.")
    clean = Cleaner(extra_names)
    logs = folder / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    repos = {r.name: r for r in suite}
    bases: dict[str, str] = {}
    manifest = []
    from .bench import task_tests

    for name, report in reports.items():
        fill_in(report)
        for t in report.tasks:
            bases[t.hash] = run_git(projects[name].root, "rev-parse", t.hash + "^").strip()
            tests = " ".join(task_tests(repos[name], projects[name], t))
            manifest.append({
                "task_id": f"{name}-{t.hash[:9]}", "repo": repos[name].url, "base_commit": bases[t.hash], "solution_commit": t.hash,
                "issue": t.prompt, "issue_url": t.issue, "test_command": repos[name].run.replace("{tests}", tests),
                "timeout": report.options.get("timeout_s"), "tests_passing": t.passing,
            })
    traces: dict[int, str] = {}
    for name, report in reports.items():
        runs = [r for c in report.cases for r in c.runs.values()] + [d["run"] for d in report.discarded]
        for r in runs:
            source = Path(r.transcript) if r.transcript else None
            if not source or not source.is_file():
                continue
            traces[id(r)] = f"logs/{name}-{source.name}"
            (folder / traces[id(r)]).write_text(clean.transcript(source.read_text(encoding="utf-8", errors="replace")), encoding="utf-8")
            for other in (source.with_suffix(".patch"), source.with_suffix(".tests.txt")):
                if other.is_file():
                    (logs / f"{name}-{other.name}").write_text(clean.text(other.read_text(encoding="utf-8", errors="replace")), encoding="utf-8")

    from .bench import differences, render_suite

    table = io.StringIO()
    writer = csv.DictWriter(table, COLUMNS, lineterminator="\n")
    writer.writeheader()
    writer.writerows({k: spreadsheet_safe(v) for k, v in row.items()} for row in rows(reports, bases, traces))
    raw = {name: clean.value(json.loads(report.to_json())) for name, report in reports.items()}
    written = {
        "tasks.jsonl": "".join(json.dumps(m, ensure_ascii=False) + "\n" for m in manifest),
        "results.csv": table.getvalue(),
        "deltas.csv": _deltas(reports),
        "results.json": json.dumps(raw, indent=1, ensure_ascii=False),
        "report.txt": render_suite(reports) + "\n",
        "README.md": _readme(reports, manifest),
    }
    if not differences(reports):  # what can't be added up can't share a chart
        written["chart.html"] = chart(reports)
    for name, text in written.items():
        (folder / name).write_text(clean.text(text), encoding="utf-8")
    clean.check(folder)
    return [*written, f"logs/ ({len(traces)} runs)"], clean.ordinary


def _deltas(reports: dict[str, OutcomeReport]) -> str:
    """One row per task and condition that is compared with the first."""
    out = io.StringIO()
    names = ("task_id", "base", "arm", "solved_base", "solved_arm", "runs_base", "runs_arm", "cost_base", "cost_arm", *(f"{k}_difference" for k in SPREADS))
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(names)
    for repo, report in reports.items():
        base = report.conditions[0]
        for name in report.conditions[1:]:
            for d in against({repo: report}, base, name)["deltas"]:
                writer.writerow([f"{repo}-{d['commit'][:9]}", base, name, *d["solved"], *d["of"], *d["cost"], *(d[k] for k in SPREADS)])
    return out.getvalue()


def _readme(reports: dict[str, OutcomeReport], manifest: list[dict]) -> str:
    first = next(iter(reports.values()))
    o = first.options
    setups = sorted({f"{m}, Claude Code {v}" for r in reports.values() for m, v in r.setups()})
    limits = {"turns": o.get("max_turns"), "minutes": (o.get("timeout_s") or 0) / 60, "dollars": o.get("max_usd"), "tokens": o.get("max_tokens")}
    left_out = [
        f"- {name} {c.hash[:9]}, repeat {c.trial}, {r.condition}: {r.error[:160]}" for name, rep in reports.items() for c in rep.cases for r in c.runs.values() if not r.counts
    ] + [
        f"- {name} {c.hash[:9]}, repeat {c.trial}, {r.condition}: this run is fine, but another condition has none to compare it with."
        for name, rep in reports.items() for c in rep.cases if c not in rep.paired() for r in c.runs.values() if r.counts
    ] + [f"- {name} {d['hash'][:9]}, repeat {d['trial']}, {d['run'].condition}: done again. {d['run'].error[:160]}" for name, rep in reports.items() for d in rep.discarded]
    again = " ".join(["tiffinai labs bench run", *reports, f"-n {max(len(r.tasks) for r in reports.values())}", f"--repeat {o.get('repeats')}",
                      *(f"-c {c}" for c in first.conditions), f"--model {o.get('model')}", f"--seed {o.get('seed', 0)}",
                      *(["--effort " + o["effort"]] if o.get("effort") else []), *(["--map"] if o.get("map") else [])])
    return "\n".join([
        "# Benchmark results", "",
        "Written by `tiffinai labs bench export`. How it works: https://github.com/tiffin-ai/tiffinai/blob/master/benchmarks/README.md", "",
        f"- Model: {'; '.join(setups) or 'no finished run'}. Effort: {o.get('effort') or 'the default'}. Temperature and seed can't be set in Claude Code.",
        f"- Tiffin AI {first.version}. Conditions: {', '.join(first.conditions)}. "
        + (f"Order drawn with seed {o['seed']}." if "seed" in o else "They took turns at going first, in a fixed order."),
        f"- {len(manifest)} tasks x {len(first.conditions)} conditions x {o.get('repeats')} repeats. Limits of a run: "
        + ", ".join(f"{v:g} {k}" for k, v in limits.items() if v) + ". One run at a time.",
        f"- Prices: list prices as Claude Code reports them, last checked {prices.CHECKED}. Not a bill.", "",
        "| File | What |", "| --- | --- |",
        "| `report.txt` | The result, in words and numbers |", "| `chart.html` | The conditions side by side, if the repos can be added up |",
        "| `results.csv` | One row per run, failed ones included. `counted`: it is in the tables |", "| `deltas.csv` | Each task's difference from the first condition |", "| `results.json` | The same with everything recorded |",
        "| `tasks.jsonl` | The tasks: starting commit, what the agent was asked, the tests |",
        "| `logs/` | Each run's transcript, its change (`.patch`) and the test output (`.tests.txt`). Folders and names of the computer are replaced |", "",
        "In `results.csv`, `input_tokens` is everything the model read, and `cached_tokens` the part that came from the cache. `total_cost_usd` is",
        "`api_cost_usd`: Tiffin AI calls no model. `tiffin_overhead_usd` is the estimated part of it for its hooks' text and its tools, so don't add it on.",
        "`tests_passed` counts tests; `success` says whether all passed.", "",
        "## What this doesn't show", "",
        "- Other agents, models or versions than the one above, or agents that can run commands: this one had file tools only.",
        "- Work without tests, tasks that take a person's judgement, or repositories unlike these.",
        "- Anything where the range includes no difference, or the guardrail says \"not shown\". Repeats of a task are not new tasks.",
        "- That the model hadn't seen the real changes in its training. That would help every condition alike.", "",
        "## Left out", "", *(left_out or ["No run was left out."]), "",
        "## Run it again", "", "```bash", again, "```", "",
        "Different numbers? Open an issue with your `results.csv`: https://github.com/tiffin-ai/tiffinai/issues", "",
    ])


# --- one chart -----------------------------------------------------------------------------------------------


def _ticks(top: float) -> list[float]:
    """0 and up to four round steps that reach ``top``."""
    if top <= 0:
        return [0.0, 1.0]
    size = 10 ** math.floor(math.log10(top / 4))
    step = next(size * m for m in (1, 2, 2.5, 5, 10) if size * m * 4 >= top)
    return [i * step for i in range(math.ceil(top / step - 1e-9) + 1)]


def _short(v: float) -> str:
    return f"{v / 1e6:.1f}M" if v >= 1e6 else f"{v / 1e3:.0f}K" if v >= 1e3 else f"{v:.0f}"


def _panel(title: str, note: str, arms: list[dict], value: Callable[[dict], float | None], span: Callable[[dict], Range | None],
           show: Callable[[float], str], top: float | None = None) -> str:
    """One measure: a dot per condition with its 95% range, on an axis from zero."""
    left, right, width, row = 168, 58, 460, 34
    ends = [v for a in arms for v in (value(a), *(span(a) or ())) if v is not None and not math.isinf(v)]
    ticks = [0, 0.25, 0.5, 0.75, 1.0] if top else _ticks(max(ends, default=0.0))
    height = row * len(arms) + 30

    def x(v: float) -> float:
        return round(left + (width - left - right) * min(v / ticks[-1], 1.0), 1)

    parts = [f'<line class="grid" x1="{x(t)}" x2="{x(t)}" y1="4" y2="{height - 24}"/><text class="tick" x="{x(t)}" y="{height - 8}" text-anchor="middle">{show(t)}</text>' for t in ticks]
    for i, a in enumerate(arms):
        y, v, r = 4 + row * i + row / 2, value(a), span(a)
        kind = "base" if i == 0 else "arm"
        parts.append(f'<text class="name" x="{left - 12}" y="{y + 4}" text-anchor="end">{html.escape(a["label"])}</text>')
        if v is None or math.isinf(v):
            parts.append(f'<text class="tick" x="{left + 6}" y="{y + 4}">{"a cost is unknown" if v is None else "half of the tasks were never solved"}</text>')
            continue
        said = f"{a['label']}: {show(v)}" + (f", 95% range {_range(r, show).strip('()')}" if r else ", too few tasks for a range")
        if r:
            parts.append(f'<line class="range {kind}" x1="{x(r[0])}" x2="{x(r[1])}" y1="{y}" y2="{y}"/>')
        parts.append(f'<circle class="dot {kind}" cx="{x(v)}" cy="{y}" r="5"/>')
        parts.append(f'<text class="value" x="{width - right + 14}" y="{y + 4}">{show(v)}</text>')
        parts.append(f'<rect class="hit" x="0" y="{y - row / 2}" width="{width}" height="{row}" tabindex="0" role="img" aria-label="{html.escape(said)}" data-said="{html.escape(said)}"/>')
    return f'<figure><figcaption><b>{title}</b><span>{note}</span></figcaption><svg viewBox="0 0 {width} {height}">{"".join(parts)}</svg></figure>'


def chart(reports: dict[str, OutcomeReport]) -> str:
    """The conditions side by side on four measures, with ranges, what was left out, and the same as a table."""
    first = next(iter(reports.values()))
    arms = [arm(reports, n) for n in first.conditions]
    checks = [against(reports, first.conditions[0], n) for n in first.conditions[1:]]
    models = ", ".join(sorted({f"{m} (Claude Code {v})" for r in reports.values() for m, v in r.setups()})) or "no finished run"

    def usd(v: float) -> str:
        return f"${v:.2f}"

    def seconds(v: float) -> str:
        return f"{v:.0f}s"

    panels = [
        _panel("Tasks solved", "higher is better", arms, lambda a: a["solved_share"], lambda a: a["solved_range"], lambda v: f"{v:.0%}", 1.0),
        _panel("Cost per solved task, median", "failed tries included, never solved is endless; lower is better", arms, lambda a: a["median_per_solved_usd"], lambda a: a["median_per_solved_range"], usd),
        _panel("Tokens per run, median", "cache included; lower is better", arms, lambda a: a["spread"]["tokens"][1], lambda a: a["median_range"]["tokens"], _short),
        _panel("Time per run, median", "without the tests; lower is better", arms, lambda a: a["spread"]["seconds"][1], lambda a: a["median_range"]["seconds"], seconds),
    ]
    head = "".join(f"<th>{t}</th>" for t in ("Condition", "Tasks", "Runs", "Solved", "Partly", "Failed", "Left out", "Cost per solved task", "Median", "All spending", "Median tokens", "Median time"))
    body = "".join("<tr>" + "".join(f"<td>{html.escape(str(v))}</td>" for v in (
        a["label"], a["tasks"], a["runs"], a["solved"], a["partial"], a["failed"], a["left_out"] + a["done_again"], _usd(a["per_solved_usd"]),
        _usd(a["median_per_solved_usd"]), f"${a['spent_everything_usd']:.2f}", f"{a['spread']['tokens'][1]:,.0f}", seconds(a["spread"]["seconds"][1]),
    )) + "</tr>" for a in arms)
    verdicts = "".join(
        f"<li>{html.escape(CONDITIONS[c['condition']].label)}: guardrail {html.escape(GUARDRAIL[c['guardrail']].format(margin=f'{MARGIN:.0%}', need=math.ceil(3 / MARGIN)))}.</li>"
        for c in checks if c["tasks"]
    )
    sizes = ", ".join(f"{name} ({len(r.tasks)})" for name, r in reports.items())
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Benchmark: conditions compared</title><style>
:root {{ color-scheme: light dark; --surface: #ffffff; --ink: #191919; --soft: #666666; --line: #e4e4e4; --arm: #257de0 }}
@media (prefers-color-scheme: dark) {{ :root {{ --surface: #191919; --ink: #efefef; --soft: #9c9c9c; --line: #363636; --arm: #338ced }} }}
body {{ font: 15px/1.5 system-ui, sans-serif; background: var(--surface); color: var(--ink); max-width: 64rem; margin: 2rem auto; padding: 0 1rem }}
h1 {{ font-size: 1.4rem; margin: 0 }} p, li {{ color: var(--soft); max-width: 46rem }}
.panels {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(min(26rem, 100%), 1fr)); gap: 1.5rem 2rem; margin: 1.5rem 0 }}
figure {{ margin: 0 }} figcaption span {{ color: var(--soft); margin-left: .5rem; font-size: 13px }} svg {{ width: 100%; height: auto; display: block }}
.grid {{ stroke: var(--line) }} .tick {{ fill: var(--soft); font-size: 11px }} .name, .value {{ fill: var(--ink); font-size: 12.5px }} .value {{ font-variant-numeric: tabular-nums }}
.range {{ stroke-width: 2; stroke-linecap: round }} .range.base {{ stroke: var(--soft) }} .range.arm {{ stroke: var(--arm) }}
.dot {{ stroke: var(--surface); stroke-width: 2 }} .dot.base {{ fill: var(--soft) }} .dot.arm {{ fill: var(--arm) }}
.hit {{ fill: transparent }} .hit:hover, .hit:focus {{ fill: var(--ink); fill-opacity: .05; outline: none }}
#tip {{ position: fixed; pointer-events: none; background: var(--ink); color: var(--surface); padding: .25rem .6rem; border-radius: 4px; font-size: 13px }}
.wide {{ overflow-x: auto }} table {{ border-collapse: collapse; font-size: 13px; font-variant-numeric: tabular-nums }}
th, td {{ text-align: left; padding: .35rem .9rem .35rem 0; border-bottom: 1px solid var(--line); vertical-align: top }}
</style></head><body>
<h1>{len({(d.repo, d.hash) for d in done(reports, first.conditions[0])})} tasks, {len(arms)} conditions</h1>
<p>{html.escape(sizes)}. {html.escape(models)}. {html.escape(str(first.options.get("repeats")))} runs of each task per condition. Dot: the result; line: 95% range. Grey is what the others are compared with.</p>
<div class="panels">{"".join(panels)}</div>
<ul>{verdicts}</ul>
<div class="wide"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>
<p>Costs are at list prices (checked {prices.CHECKED}), not a bill. Runs that ran out of time or budget count. "Left out" are runs that failed for reasons outside the condition; the README next to this file lists them.</p>
<div id="tip" hidden></div>
<script>
const tip = document.getElementById("tip");
for (const mark of document.querySelectorAll(".hit")) {{
  const show = (x, y) => {{ tip.textContent = mark.dataset.said; tip.hidden = false; tip.style.left = Math.min(x + 12, innerWidth - tip.offsetWidth - 8) + "px"; tip.style.top = y + 14 + "px"; }};
  mark.addEventListener("pointermove", (e) => show(e.clientX, e.clientY));
  mark.addEventListener("focus", () => {{ const b = mark.getBoundingClientRect(); show(b.left + b.width / 2, b.top); }});
  for (const end of ["pointerleave", "blur"]) mark.addEventListener(end, () => {{ tip.hidden = true; }});
}}
</script></body></html>
"""


def baseline_first(reports: dict[str, OutcomeReport], name: str) -> None:
    """Compare with ``name`` instead of the condition that was given first."""
    for repo, report in reports.items():
        if name not in report.conditions:
            raise ValueError(f"{repo} was not run with the condition {name}. It has: {', '.join(report.conditions)}.")
        report.conditions = [name, *(c for c in report.conditions if c != name)]
