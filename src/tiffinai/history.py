"""The task map: which files matter for a task, learned from the repo's git history."""

from __future__ import annotations

import math
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from itertools import combinations
from pathlib import Path

from .index import Index
from .project import Project, run_git
from .text import identifiers, terms

RECORD_SEP, FIELD_SEP = "\x1e", "\x1f"
BULK_COMMIT_FILES = 40  # commits touching more files are refactors/formatting: down-weighted
COCHANGE_MAX_FILES = 15  # only count co-change in focused commits
HALF_LIFE_DAYS = 180


@dataclass
class MapEntry:
    path: str
    score: float = 0.0
    reasons: list[str] = field(default_factory=list)
    symbols: list[str] = field(default_factory=list)

    def render(self) -> str:
        line = f"- `{self.path}`"
        if self.symbols:
            line += f" ({', '.join(self.symbols[:4])})"
        if self.reasons:
            line += f": {'; '.join(self.reasons[:2])}"
        return line


# --- learn -------------------------------------------------------------------

def read_history(project: Project, max_commits: int = 5000) -> list[dict]:
    fmt = f"{RECORD_SEP}%H{FIELD_SEP}%ct{FIELD_SEP}%s{FIELD_SEP}%b{FIELD_SEP}"
    out = run_git(
        project.root, "log", "--no-merges", f"-n{max_commits}", f"--pretty=format:{fmt}", "--name-only"
    )
    commits = []
    for record in out.split(RECORD_SEP):
        if not record.strip():
            continue
        parts = record.split(FIELD_SEP)
        if len(parts) < 5:
            continue
        sha, ts, subject, body, names = parts[0], parts[1], parts[2], parts[3], parts[4]
        files = [f.strip() for f in names.splitlines() if f.strip()]
        if not files:
            continue
        commits.append({"hash": sha.strip(), "ts": int(ts), "subject": subject.strip(), "body": body.strip(), "files": files})
    return commits


def count_cochange(commits: list[dict]) -> dict[tuple[str, str], int]:
    pairs: Counter[tuple[str, str]] = Counter()
    for c in commits:
        files = sorted(set(c["files"]))
        if 1 < len(files) <= COCHANGE_MAX_FILES:
            for a, b in combinations(files, 2):
                pairs[(a, b)] += 1
                pairs[(b, a)] += 1
    return {k: v for k, v in pairs.items() if v >= 2}


def learn(project: Project, index: Index, max_commits: int = 5000) -> int:
    if not project.is_git:
        raise RuntimeError("This folder is not a git repository, so there is no history to learn from.")
    commits = read_history(project, max_commits)
    index.replace_history(commits, count_cochange(commits))
    index.set_meta("learned_at", str(int(time.time())))
    index.set_meta("learned_head", run_git(project.root, "rev-parse", "HEAD").strip())
    return len(commits)


# --- map ---------------------------------------------------------------------

SYMBOL_PATTERNS = [
    re.compile(r"^\s*(?:async\s+)?def\s+([A-Za-z_]\w*)"),  # Python
    re.compile(r"^\s*class\s+([A-Za-z_]\w*)"),  # Python, PHP, JS, TS, Java
    re.compile(r"^\s*(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)"),  # JS/TS/PHP
    re.compile(r"^\s*(?:public|private|protected|static|\s)*function\s+([A-Za-z_]\w*)"),  # PHP methods
    re.compile(r"^\s*func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)"),  # Go
    re.compile(r"^\s*(?:export\s+)?const\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?\("),  # JS arrow fns
]


def find_symbols(path: Path, words: list[str], limit: int = 4) -> list[str]:
    """Names of functions/classes in the file whose names contain a task term."""
    if not words or not path.is_file() or path.stat().st_size > 1_000_000:
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return []
    found: list[str] = []
    for line in lines:
        for pattern in SYMBOL_PATTERNS:
            m = pattern.match(line)
            if m:
                name = m.group(1)
                lname = name.lower()
                if any(w in lname for w in words) and name not in found:
                    found.append(name)
                break
        if len(found) >= limit:
            break
    return found


def code_search(project: Project, task: str, existing: set[str], max_words: int = 6) -> dict[str, list[str]]:
    """Files whose contents mention code-like words from the task (git grep)."""
    hits: dict[str, list[str]] = defaultdict(list)
    if not project.is_git:
        return hits
    for word in identifiers(task)[:max_words]:
        out = run_git(project.root, "grep", "-l", "-I", "-i", "-F", "-e", word)
        files = [f for f in out.splitlines() if f in existing]
        if 0 < len(files) <= 25:  # a word found everywhere says nothing
            for f in files:
                hits[f].append(word)
    return hits


def task_map(
    project: Project,
    index: Index,
    task: str,
    k: int = 8,
    before_ts: int | None = None,
    now: float | None = None,
) -> list[MapEntry]:
    """Rank files for a task. ``before_ts`` limits history to before a time (used by eval, no leakage)."""
    existing = set(project.tracked_files())
    now = now or time.time()
    entries: dict[str, MapEntry] = {}
    similar: dict[str, list[str]] = defaultdict(list)

    hits = index.search_commits(task, k=30, before_ts=before_ts)
    total = index.commit_count()
    freq = index.file_frequencies()

    def specificity(path: str) -> float:
        """Down-weight files that change in a large share of all commits (changelogs, lockfiles)."""
        n = freq.get(path, 0)
        if total < 20 or n == 0:
            return 1.0
        return max(0.15, min(1.0, math.log(total / n) / math.log(20)))

    top = max((h.score for h in hits), default=0.0) or 1.0
    for hit in hits:
        sim = hit.score / top
        age_days = max(0.0, (now - hit.ts) / 86400)
        recency = 0.5 ** (age_days / HALF_LIFE_DAYS)
        size = len(hit.files)
        weight = sim * (0.3 + 0.7 * recency) / (1 + math.log(size)) * (0.2 if size > BULK_COMMIT_FILES else 1.0)
        for f in hit.files:
            if f not in existing:
                continue
            entry = entries.setdefault(f, MapEntry(f))
            entry.score += weight * specificity(f)
            similar[f].append(hit.subject)

    for f, subjects in similar.items():
        n = len(subjects)
        example = subjects[0][:60]
        entries[f].reasons.append(
            f"changed in {n} similar past change{'s' if n > 1 else ''} (e.g. \"{example}\")"
        )

    for f, words in code_search(project, task, existing).items():
        entry = entries.setdefault(f, MapEntry(f))
        entry.score += 0.35 * min(len(words), 3) * specificity(f)
        entry.reasons.append(f"mentions {', '.join(f'`{w}`' for w in words[:3])}")

    ranked = sorted(entries.values(), key=lambda e: (-e.score, e.path))
    for entry in ranked[:3]:
        for other, n in index.neighbours(entry.path):
            if other in existing:
                neighbour = entries.setdefault(other, MapEntry(other))
                if not any(r.startswith("usually changes with") for r in neighbour.reasons):
                    neighbour.score += 0.15 * min(n, 5) / 5
                    neighbour.reasons.append(f"usually changes with `{entry.path}` ({n} times)")

    ranked = sorted(entries.values(), key=lambda e: (-e.score, e.path))[:k]
    words = terms(task, min_len=4)
    for entry in ranked:
        entry.symbols = find_symbols(project.root / entry.path, words)
    return ranked


def render_map(entries: list[MapEntry]) -> str:
    if not entries:
        return ""
    return "Files most likely to matter for this task (from git history and code search):\n" + "\n".join(
        e.render() for e in entries
    )
