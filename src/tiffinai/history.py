"""The task map: which files matter for a task, learned from the repo's git history."""

from __future__ import annotations

import math
import re
import subprocess
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import lru_cache
from itertools import combinations
from pathlib import Path
from typing import Callable

from .index import Index
from .project import MAP_HEADER, Project, run_git
from .text import has_substance, identifiers, shares_enough, terms

RECORD_SEP, FIELD_SEP = "\x1e", "\x1f"
BULK_COMMIT_FILES = 40  # commits touching more files are refactors/formatting: down-weighted
COCHANGE_MAX_FILES = 15  # only count co-change in focused commits
HALF_LIFE_DAYS = 180
# How much files that changed alongside the agent's edits count, relative to the best task match.
# 0.5 scored best in `tiffinai labs eval map`; more crowds out the task text and scores worse.
SESSION_WEIGHT = 0.5
MAX_MENTIONS = 25  # a word found in more files than this says nothing about the task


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


@dataclass
class AsOf:
    """The repo just before a past change, so scoring a map on that change can't peek at the answer."""

    rev: str  # the change's parent commit: the code as it was before the change
    ts: int  # only history older than this counts
    files: set[str]  # files tracked at ``rev``
    freq: dict[str, int]  # how many earlier commits touched each file
    total: int  # how many earlier commits there are
    neighbours: Callable[[str], list[tuple[str, int]]]  # files that changed together, before ``ts``
    commits_with: Callable[[str], list[tuple[int, list[str]]]]  # earlier (ts, files) touching a file


def changed_alongside(path: str, commits: list[tuple[int, list[str]]], now: float) -> dict[str, tuple[float, int]]:
    """Files that changed in the same commits as ``path``: weight (recent, small commits count more), count."""
    found: dict[str, tuple[float, int]] = {}
    for ts, files in commits:
        others = set(files) - {path}
        if not others or len(files) > BULK_COMMIT_FILES:
            continue
        recency = 0.5 ** (max(0.0, now - ts) / 86400 / HALF_LIFE_DAYS)
        weight = (0.3 + 0.7 * recency) / (1 + math.log(len(files)))
        for f in others:
            w, n = found.get(f, (0.0, 0))
            found[f] = (w + weight, n + 1)
    return found


# --- learn -------------------------------------------------------------------

def read_history(project: Project, max_commits: int = 5000, rev_range: str | None = None) -> list[dict]:
    """Commits newest first (merges left out), each with its message and the files it changed."""
    fmt = f"{RECORD_SEP}%H{FIELD_SEP}%ct{FIELD_SEP}%s{FIELD_SEP}%b{FIELD_SEP}"
    args = ["log", "--no-merges", f"-n{max_commits}", f"--pretty=format:{fmt}", "--name-only"]
    out = run_git(project.root, *args, *([rev_range] if rev_range else []))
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
    head = run_git(project.root, "rev-parse", "HEAD").strip()
    commits = read_history(project, max_commits)
    index.replace_history(commits, count_cochange(commits))
    _mark_learned(index, head)
    return len(commits)


def _mark_learned(index: Index, head: str) -> None:
    index.set_meta("learned_at", str(int(time.time())))
    index.set_meta("learned_head", head)


def refresh(project: Project, index: Index, max_commits: int = 5000) -> int:
    """Catch the learned history up with HEAD; returns how many commits were read (0 = already current).

    Commits added on top of what was learned are read on their own, which is quick. Anything else
    (nothing learned yet, a rebase, a switch to an unrelated branch) means learning from scratch.
    """
    if not project.is_git:
        return 0
    head = run_git(project.root, "rev-parse", "HEAD").strip()
    learned = index.get_meta("learned_head")
    if not head or head == learned:
        return 0
    if learned and run_git(project.root, "merge-base", learned, head).strip() == learned:
        new = read_history(project, max_commits, rev_range=f"{learned}..{head}")
        if len(new) < max_commits:
            index.add_history(new)
            files = index.commit_files()
            freq = Counter(f for fs in files for f in set(fs))
            index.replace_stats(freq, count_cochange([{"files": fs} for fs in files]))
            _mark_learned(index, head)
            return len(new)
    return learn(project, index, max_commits)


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


_CAMEL = re.compile(r"[a-z0-9][A-Z]")

# Instruction files never go on the map: the agent already has them. Down-weighting other
# "housekeeping" files from the first commit (lock files, manifests, READMEs) was measured with
# `tiffinai labs eval map` and hurt: in young repos most changes really do touch them. The frequency
# penalty in task_map handles them once a repo has 20+ commits.
INSTRUCTION_FILES = {"claude.md", "claude.local.md", "agents.md", "gemini.md", ".cursorrules", "copilot-instructions.md"}


def file_weight(path: str) -> float:
    """0 for files never worth listing on a map (instruction files, Tiffin AI's own), else 1."""
    name = path.rsplit("/", 1)[-1].lower()
    if name in INSTRUCTION_FILES or path.startswith((".context/", ".tiffinai/")):
        return 0.0
    return 1.0


def code_words(task: str, existing: set[str]) -> list[str]:
    """Words in the task worth searching the code for.

    Names that look like code (snake_case, camelCase, with digits, or in backticks) always count.
    A plain word counts only if a file or folder here is named after it ("inventory" when there is an
    inventory.py), so everyday words like "access" or "remaining" don't pull in every file using them.
    """
    path_words = {w for f in existing for w in re.split(r"[/._\-]+", f.lower()) if len(w) >= 4}
    quoted = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", " ".join(re.findall(r"`([^`]+)`", task))))
    words = []
    for word in identifiers(task):
        looks_like_code = "_" in word or _CAMEL.search(word) or any(c.isdigit() for c in word) or word in quoted
        if looks_like_code or word.lower() in path_words:
            words.append(word)
    return words


@lru_cache(maxsize=4096)
def _grep_at(root: str, rev: str, word: str) -> tuple[str, ...]:
    """Files mentioning ``word`` at a fixed commit. Commits never change, so this is cached."""
    out = run_git(Path(root), "grep", "-l", "-I", "-i", "-F", "-e", word, rev)
    return tuple(line[len(rev) + 1 :] for line in out.splitlines() if line.startswith(rev + ":"))


def _changed_files(project: Project) -> set[str]:
    """Tracked files whose content differs from what git has stored (or that were deleted)."""
    return {f for f in run_git(project.root, "ls-files", "--modified", "-z").split("\0") if f}


def _file_mentions(path: Path, word: str) -> bool:
    try:
        data = path.read_bytes()
    except OSError:
        return False  # deleted
    return b"\0" not in data[:8000] and word.lower().encode() in data.lower()  # text files only, as git does


def _grep_now(project: Project, word: str, existing: set[str], changed: set[str]) -> list[str]:
    """Files mentioning ``word``, or none if more than MAX_MENTIONS do.

    This was most of the prompt hook's time in a large repo, so it searches git's stored copy, which
    is much faster than opening every file, and reads only the ``changed`` files itself. And it ends
    as soon as the word is too common: finishing would be for a result that is thrown away.
    """
    found = [f for f in changed if f in existing and _file_mentions(project.root / f, word)]
    cmd = ["git", "grep", "--cached", "-l", "-I", "-i", "-F", "-e", word]
    with subprocess.Popen(
        cmd, cwd=project.root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, encoding="utf-8", errors="replace",
    ) as proc:
        for line in proc.stdout or ():
            name = line.rstrip("\n")
            if name in existing and name not in changed:
                found.append(name)
            if len(found) > MAX_MENTIONS:
                proc.kill()
                return []
    return sorted(found) if len(found) <= MAX_MENTIONS else []


def code_search(
    project: Project, task: str, existing: set[str], max_words: int = 6, rev: str | None = None
) -> dict[str, list[str]]:
    """Files whose contents mention code-like words from the task (git grep), now or at ``rev``."""
    hits: dict[str, list[str]] = defaultdict(list)
    if not project.is_git:
        return hits

    words = code_words(task, existing)[:max_words]
    if not words:
        return hits
    changed = set() if rev else _changed_files(project)

    def mentions(word: str) -> list[str]:
        if rev:
            return [f for f in _grep_at(str(project.root), rev, word) if f in existing]
        return _grep_now(project, word, existing, changed)

    with ThreadPoolExecutor(len(words)) as pool:  # each search is a git process; the hook waits for them all
        results = list(pool.map(mentions, words))
    for word, files in zip(words, results):
        if len(files) <= MAX_MENTIONS:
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
    as_of: AsOf | None = None,
    edited: list[str] | None = None,
) -> list[MapEntry]:
    """Rank files for a task.

    ``edited`` lists files the agent has already edited this session: files that changed alongside
    them in the past rank higher, and they themselves are left out, since the agent has them.
    ``as_of`` sees the repo as it was before a past change (for scoring).
    """
    if as_of:
        existing, before_ts, now, rev = as_of.files, as_of.ts, float(as_of.ts), as_of.rev
        total, freq, neighbours = as_of.total, as_of.freq, as_of.neighbours
        commits_with = as_of.commits_with
    else:
        existing, now, rev = set(project.tracked_files()), now or time.time(), None
        total, freq, neighbours = index.commit_count(), index.file_frequencies(), index.neighbours
        commits_with = index.commits_with
    existing = {f for f in existing if file_weight(f) > 0}
    entries: dict[str, MapEntry] = {}
    similar: dict[str, list[str]] = defaultdict(list)

    hits = index.search_commits(task, k=30, before_ts=before_ts) if has_substance(task) else []
    if not any(shares_enough(task, h.text, h.subject + " " + " ".join(h.files)) for h in hits):
        hits = []  # nothing really matches the task: no history beats guessing from loose word matches

    def specificity(path: str) -> float:
        """Down-weight housekeeping files, and files that change in a large share of all commits."""
        n = freq.get(path, 0)
        if total < 20 or n == 0:
            return file_weight(path)
        return file_weight(path) * max(0.15, min(1.0, math.log(total / n) / math.log(20)))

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

    for f, words in code_search(project, task, existing, rev=rev).items():
        entry = entries.setdefault(f, MapEntry(f))
        entry.score += 0.35 * min(len(words), 3) * specificity(f)
        entry.reasons.append(f"mentions {', '.join(f'`{w}`' for w in words[:3])}")

    ranked = sorted(entries.values(), key=lambda e: (-e.score, e.path))
    for entry in ranked[:3]:
        for other, n in neighbours(entry.path):
            if other in existing:
                neighbour = entries.setdefault(other, MapEntry(other))
                if not any(r.startswith("usually changes with") for r in neighbour.reasons):
                    neighbour.score += 0.15 * min(n, 5) / 5 * file_weight(other)
                    neighbour.reasons.append(f"usually changes with `{entry.path}` ({n} times)")

    have = set(edited or [])
    if have:
        best_task_match = max((e.score for e in entries.values()), default=0.0) or 1.0
        alongside: dict[str, tuple[float, int, str]] = {}
        for path in dict.fromkeys(edited or []):
            for f, (w, n) in changed_alongside(path, commits_with(path), now).items():
                if f in existing and f not in have:
                    total_w, total_n, via = alongside.get(f, (0.0, 0, path))
                    alongside[f] = (total_w + w, total_n + n, via)
        strongest = max((w for w, _, _ in alongside.values()), default=0.0) or 1.0
        for f, (w, n, via) in alongside.items():
            entry = entries.setdefault(f, MapEntry(f))
            entry.score += SESSION_WEIGHT * best_task_match * w / strongest * file_weight(f)
            entry.reasons.insert(0, f"changed alongside `{via}`, which you edited ({n} time{'s' if n > 1 else ''})")

    ranked = sorted((e for e in entries.values() if e.path not in have), key=lambda e: (-e.score, e.path))[:k]
    if not as_of:  # symbols are for reading the map; scoring doesn't need them
        words = terms(task, min_len=4)
        for entry in ranked:
            entry.symbols = find_symbols(project.root / entry.path, words)
    return ranked


def render_map(entries: list[MapEntry]) -> str:
    if not entries:
        return ""
    return f"{MAP_HEADER} (from git history and code search):\n" + "\n".join(
        e.render() for e in entries
    )
