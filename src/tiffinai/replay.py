"""`tiffinai replay`: what would a rule have said about past changes?

Before a rule may stop anyone, look at what it would have flagged. Each past commit is checked as a
contribution of its own: only the lines it added count, in the same way as in `tiffinai check`.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .approval import visible
from .changes import PastChange, past_changes, whole_file
from .checks import new_hits, rule_problems, satisfied, seen_by, targets, triggered
from .chunk import WHOLE_KINDS, Chunk, ChunkError, parse_chunk
from .project import Project
from .text import any_glob

SHOWN = 20


class ReplayError(ValueError):
    pass


@dataclass
class Hit:
    file: str
    line: int
    text: str


@dataclass
class Flagged:
    commit: str
    day: str
    subject: str
    hits: list[Hit]


@dataclass
class Replay:
    rule: str
    asked: int  # how many commits were asked for
    commits: int  # how many there were
    relevant: int  # of those, how many touched files the rule is about
    flagged: list[Flagged] = field(default_factory=list)
    today: int = 0  # lines that match in the code as it is now
    today_files: int = 0
    whole: bool = False  # a rule about the change as a whole: each commit is one finding, not lines

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2)

    def render(self) -> str:
        n, lines = len(self.flagged), sum(len(f.hits) for f in self.flagged)
        out = []
        for f in self.flagged[:SHOWN]:
            out.append(f"{f.commit[:9]}  {f.day}  {visible(f.subject)[:90]}")
            out += [f"    {visible(h.file)}{f':{h.line}' if h.line else ''}: {visible(h.text.strip())[:140]}" for h in f.hits[:3]]
            if len(f.hits) > 3:
                out.append(f"    and {len(f.hits) - 3} more")
        if n > SHOWN:
            out.append(f"... and {n - SHOWN} older ones (--json lists them all)")
        if out:
            out.append("")
        looked = f"the last {self.commits} commits" if self.commits != 1 else "the only commit"
        found = "" if self.whole else f" ({lines} line{'' if lines == 1 else 's'})"
        out.append(f"[{self.rule}] would have flagged {n} of {looked}{found}. {self.relevant} of them touched files it is about.")
        if self.whole and n:
            out.append(
                "Each commit is judged on its own. If the other file usually comes in a later commit of the same "
                "pull request, those commits look worse here than they will in a pull request."
            )
        if self.today:
            out.append(
                f"{self.today} line{'' if self.today == 1 else 's'} in {self.today_files} file{'' if self.today_files == 1 else 's'} "
                "match today. Nobody is asked to fix those: only new lines are checked."
            )
        if n and self.whole:
            out.append("Were these real problems? If some were fine, narrow its paths or add a pattern, or start with `mode: trial`.")
        elif n:
            out.append("Were these real problems? If some were fine, make the pattern narrower, or start with `mode: trial`.")
        elif not self.relevant:
            out.append("So this says nothing about the rule yet. Check its paths.")
        else:
            out.append("Either nobody did this, or the pattern misses it. Try it on a line you know is wrong.")
        return "\n".join(out)


def find_rule(project: Project, name: str) -> Chunk:
    """A rule by its id or its file. Drafts (file names that start with _) count too: that is when a
    replay is most useful."""
    path = Path(name)
    files = [path] if path.suffix == ".md" and path.is_file() else sorted(project.context_dir.rglob("*.md"))
    for file in files:
        try:
            chunk = parse_chunk(file.resolve(), file.resolve().parent if files == [path] else project.root)
        except (ChunkError, OSError, ValueError):
            continue
        if files == [path] or chunk.id == name:
            return chunk
    raise ReplayError(f"There is no rule called {name!r} in .context/, and no readable rule file of that name.")


def pattern_rule(pattern: str, paths: list[str]) -> Chunk:
    """A rule that isn't written down yet."""
    return Chunk(id="this pattern", body="", source="", paths=paths, enforce={"kind": "grep", "pattern": pattern})


def in_code_now(project: Project, rules: list[Chunk], tracked: list[str] | None = None) -> dict[str, tuple[int, int]]:
    """How many lines, in how many files, each `grep` rule matches in the code as it is. Each file is read once for all of them."""
    out = {rule.id: (0, 0) for rule in rules}
    patterns = [(rule, re.compile(str((rule.enforce or {})["pattern"]))) for rule in rules]
    for name in project.tracked_files() if tracked is None else tracked:
        about = [(rule, pattern) for rule, pattern in patterns if not rule.paths or any_glob(name, rule.paths)]
        if not about or not (now := whole_file(project, name)):
            continue
        for rule, pattern in about:
            if targets(rule, [now]) and (found := sum(1 for _, line in now.added() if pattern.search(line))):
                lines, files = out[rule.id]
                out[rule.id] = lines + found, files + 1
    return out


def replay(
    project: Project, rule: Chunk, n: int = 200, rev: str = "HEAD",
    past: list[PastChange] | None = None, now: tuple[int, int] | None = None,
) -> Replay:
    """The rule against the last ``n`` commits. ``past``: those commits, and ``now``: what `in_code_now` found, when
    they were read already together with other rules."""
    if not rule.enforced:
        raise ReplayError(f"[{rule.id}] has no `enforce` check, so there is nothing to replay.")
    if problems := rule_problems(rule):
        raise ReplayError(f"[{rule.id}] {'; '.join(problems)}")
    if rule.command:
        raise ReplayError(f"[{rule.id}] runs a command. Only `grep` and `change` rules can be replayed: they just read the history.")
    if rule.kind in WHOLE_KINDS:
        return _replay_whole(project, rule, n, rev, past)
    pattern = re.compile(str((rule.enforce or {})["pattern"]))
    out = Replay(rule.id, n, 0, 0)
    for old in past_changes(project, n, rev) if past is None else past:
        out.commits += 1
        about = targets(rule, old.files)
        out.relevant += bool(about)
        hits = [Hit(c.path, line, m.string) for c, line, m in new_hits(pattern, seen_by(rule, old.files))] if about else []
        if hits:
            out.flagged.append(Flagged(old.commit, old.day, old.subject, hits))
    out.today, out.today_files = in_code_now(project, [rule])[rule.id] if now is None else now
    return out


def _replay_whole(project: Project, rule: Chunk, n: int, rev: str, past: list[PastChange] | None = None) -> Replay:
    """A `change` rule against past commits: each commit as a change of its own."""
    out = Replay(rule.id, n, 0, 0, whole=True)
    wanted = ", ".join(rule.requires)
    for old in past_changes(project, n, rev) if past is None else past:
        out.commits += 1
        out.relevant += bool(targets(rule, old.files))
        if (where := triggered(rule, old.files)) and not satisfied(rule, old.files):
            out.flagged.append(Flagged(old.commit, old.day, old.subject, [Hit(where[0], where[1] or 0, f"no change to {wanted}")]))
    return out
