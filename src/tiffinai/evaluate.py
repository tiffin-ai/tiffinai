"""`tiffinai labs eval map`: score the task map on the repo's own history.

Each recent commit is a test case: its message is the task, and the files it
changed are the answer. The map is built only from what existed just before
that commit (earlier history and the code at its parent), so it can't peek.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import asdict, dataclass

from .history import COCHANGE_MAX_FILES, AsOf, file_weight, read_history, task_map
from .index import Index
from .project import Project, run_git

SEEDS = 3  # starting files tried per multi-file change when scoring the session-aware map


@dataclass
class CaseResult:
    hash: str
    subject: str
    files: list[str]  # files the change edited that existed before it: the answer
    found: list[str]  # the ones the map listed
    baseline_found: list[str]  # the ones code search alone listed
    # Once the agent has edited one of the files: share of the rest the map lists, with and
    # without knowing what it's working on. None for changes of a single file.
    after_first: float | None = None
    after_first_without: float | None = None

    @property
    def recall(self) -> float:
        return len(self.found) / len(self.files)

    @property
    def baseline_recall(self) -> float:
        return len(self.baseline_found) / len(self.files)


def _mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


@dataclass
class MapScore:
    k: int
    max_files: int
    cases: list[CaseResult]
    full_message: bool = False

    @property
    def recall(self) -> float:
        return _mean([c.recall for c in self.cases])

    @property
    def hit_rate(self) -> float:
        return _mean([1.0 if c.found else 0.0 for c in self.cases])

    @property
    def baseline_recall(self) -> float:
        return _mean([c.baseline_recall for c in self.cases])

    @property
    def baseline_hit_rate(self) -> float:
        return _mean([1.0 if c.baseline_found else 0.0 for c in self.cases])

    @property
    def multi_file(self) -> list[CaseResult]:
        return [c for c in self.cases if c.after_first is not None]

    @property
    def after_first(self) -> float:
        return _mean([c.after_first for c in self.multi_file if c.after_first is not None])

    @property
    def after_first_without(self) -> float:
        return _mean([c.after_first_without for c in self.multi_file if c.after_first_without is not None])

    def render(self, misses: int = 5) -> str:
        task = "full commit message" if self.full_message else "commit subject"
        lines = [
            f"Map scored on {len(self.cases)} past changes (1-{self.max_files} files each), "
            "seeing only what existed before each one.",
            f"Task text: each change's {task}.",
            "",
            f"  {'':28} {'files found':>12} {'at least one':>14}",
            f"  {f'Tiffin AI map, top {self.k}':28} {self.recall:>12.1%} {self.hit_rate:>14.1%}",
            f"  {f'code search alone, top {self.k}':28} {self.baseline_recall:>12.1%} {self.baseline_hit_rate:>14.1%}",
        ]
        if self.multi_file:
            lines += [
                "",
                f"After the agent has edited one of the files ({len(self.multi_file)} changes of 2+ files), "
                "share of the rest it lists:",
                f"  {'using what the agent is working on':38} {self.after_first:>7.1%}",
                f"  {'from the task text alone':38} {self.after_first_without:>7.1%}",
            ]
        missed = [c for c in self.cases if not c.found][:misses]
        if missed:
            lines += ["", f"Changes it missed completely ({len(missed)} shown):"]
            for c in missed:
                lines.append(f"  - {c.hash[:7]} \"{c.subject[:60]}\": needed {', '.join(c.files[:3])}")
        return "\n".join(lines)

    def to_json(self) -> str:
        summary = {
            "k": self.k,
            "full_message": self.full_message,
            "cases": len(self.cases),
            "recall": self.recall,
            "hit_rate": self.hit_rate,
            "baseline_recall": self.baseline_recall,
            "baseline_hit_rate": self.baseline_hit_rate,
            "multi_file_cases": len(self.multi_file),
            "after_first": self.after_first,
            "after_first_without": self.after_first_without,
        }
        return json.dumps({"summary": summary, "cases": [asdict(c) for c in self.cases]}, indent=2)


def _files_at(project: Project, rev: str) -> set[str]:
    out = run_git(project.root, "ls-tree", "-r", "--name-only", rev)
    return {line for line in out.splitlines() if line}


def score_map(
    project: Project, index: Index, n: int = 40, k: int = 8, max_files: int = 15, full_message: bool = False
) -> MapScore:
    """Score the map on the newest ``n`` focused commits, replaying history so nothing leaks.

    The task is the commit's subject line by default: it reads like a request. The body is written
    after the fix and often names the code it changed, so ``full_message`` makes the test easier.
    """
    commits = read_history(project)  # newest first, merges excluded

    # The test cases: recent commits of 1..max_files files that edited at least one existing file.
    cases: dict[str, tuple[set[str], list[str]]] = {}
    for c in commits:
        if len(cases) == n:
            break
        if not 1 <= len(c["files"]) <= max_files:
            continue
        before = _files_at(project, c["hash"] + "^")  # empty for the first commit
        # Files the map never lists (instruction files the agent already has) are not part of the answer.
        answer = sorted(f for f in set(c["files"]) if f in before and file_weight(f) > 0)
        if answer:
            cases[c["hash"]] = (before, answer)

    # Replay history oldest first, so each case sees only the commits before it.
    together: dict[str, Counter[str]] = {}
    by_file: dict[str, list[tuple[int, list[str]]]] = {}
    freq: Counter[str] = Counter()
    total = 0
    results: dict[str, CaseResult] = {}

    def neighbours(path: str, limit: int = 3, min_n: int = 2) -> list[tuple[str, int]]:
        pairs = [(other, m) for other, m in together.get(path, Counter()).items() if m >= min_n]
        return sorted(pairs, key=lambda p: (-p[1], p[0]))[:limit]

    for c in reversed(commits):
        if c["hash"] in cases:
            before, answer = cases[c["hash"]]
            rev = c["hash"] + "^"
            task = (c["subject"] + "\n" + c["body"]).strip() if full_message else c["subject"]
            seen = AsOf(
                rev=rev, ts=c["ts"], files=before, freq=freq, total=total,
                neighbours=neighbours, commits_with=lambda p: by_file.get(p, []),
            )
            blind = AsOf(
                rev=rev, ts=0, files=before, freq={}, total=0,
                neighbours=lambda _p: [], commits_with=lambda _p: [],
            )
            listed = {e.path for e in task_map(project, index, task, k=k, as_of=seen)}
            searched = {e.path for e in task_map(project, index, task, k=k, as_of=blind)}
            result = CaseResult(
                hash=c["hash"],
                subject=c["subject"],
                files=answer,
                found=[f for f in answer if f in listed],
                baseline_found=[f for f in answer if f in searched],
            )
            if len(answer) > 1:
                with_session, without = [], []
                for first in answer[:SEEDS]:  # the agent started on this file; how much of the rest is mapped?
                    rest = [f for f in answer if f != first]
                    mapped = task_map(project, index, task, k=k, as_of=seen, edited=[first])
                    got = {e.path for e in mapped}
                    with_session.append(sum(f in got for f in rest) / len(rest))
                    without.append(sum(f in listed for f in rest) / len(rest))
                result.after_first, result.after_first_without = _mean(with_session), _mean(without)
            results[c["hash"]] = result
        files = sorted(set(c["files"]))
        freq.update(files)
        total += 1
        for f in files:
            by_file.setdefault(f, []).append((c["ts"], files))
        if 1 < len(files) <= COCHANGE_MAX_FILES:
            for a in files:
                row = together.setdefault(a, Counter())
                row.update(b for b in files if b != a)

    ordered = [results[h] for h in cases if h in results]  # newest first
    return MapScore(k=k, max_files=max_files, cases=ordered, full_message=full_message)
