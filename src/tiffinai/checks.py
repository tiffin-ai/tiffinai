"""Rules as code: run each rule's `enforce` check on what a contribution adds.

Nothing here uses AI. A `grep` rule looks for a pattern in the added lines. A `change` rule asks that when
its files change, another file changes too. A `lint` or `script` rule runs a command of the project's, and
only if the caller says it may.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from functools import partial

from .approval import named_files
from .changes import FileChange, Hunk
from .chunk import COMMAND_KINDS, ENFORCE_KINDS, MODES, WHOLE_KINDS, Chunk
from .project import CONTEXT_DIR, Project, your_environment
from .text import any_glob

MAX_HITS_PER_FILE = 5  # of a pattern. What a command reports is always shown in full
ELSEWHERE = "On lines you did not change, please look:"
MOVED = 20  # letters and digits: a shorter run of lines, such as a lone `pass`, proves nothing about a move
NEVER_RAN = (126, 127)  # what a shell answers when it can't start a command
COMMAND_LENGTH = 6_000 if os.name == "nt" else 100_000  # cmd.exe stops at 8,191 characters
LINE_BREAK = re.compile(r"[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]")  # whatever some editor starts a new line at


@dataclass(frozen=True)
class LineFix:
    """A flagged line as it is, and as the rule's own fix would leave it. Both without a line break."""

    before: str
    after: str


@dataclass
class Violation:
    rule_id: str
    message: str
    file: str | None = None
    line: int | None = None
    trial: bool = False
    # The line put right, for an editor and as JSON: nothing here applies it. Worked out when it is asked for, so the hooks,
    # which don't show it, never wait for the pattern to look at one more line.
    make_fix: Callable[[], LineFix | None] | None = field(default=None, repr=False, compare=False)

    @property
    def fix(self) -> LineFix | None:
        return self.make_fix() if self.make_fix else None

    def __str__(self) -> str:
        where = ""
        if self.file:
            where = f"{self.file}:{self.line}: " if self.line else f"{self.file}: "
        return f"{where}[{self.rule_id}] {self.message}"


@dataclass
class CheckResult:
    violations: list[Violation] = field(default_factory=list)
    elsewhere: list[Violation] = field(default_factory=list)  # in changed files, but on lines that were there before
    waiting: list[Chunk] = field(default_factory=list)  # their commands may not run, so they found nothing out
    notes: list[str] = field(default_factory=list)
    applied: list[Chunk] = field(default_factory=list)  # rules that are about the changed files
    unchecked: list[Chunk] = field(default_factory=list)  # those about the files that didn't run to the end: never a pass
    unread: dict[str, str] = field(default_factory=dict)  # of those, by id: the files whose lines could not be read
    # How often each rule found each problem, as (file, what it looks like). Line numbers are left out, so that
    # a problem is still the same one after it moved. Only for counting, and never written anywhere as it is.
    problems: dict[str, Counter[tuple[str, str]]] = field(default_factory=dict)

    @property
    def blocking(self) -> list[Violation]:
        return [v for v in self.violations if not v.trial]


def rule_problems(chunk: Chunk) -> list[str]:
    """Why a rule's check can't work, for the person who writes it."""
    enforce = chunk.enforce or {}
    kind = enforce.get("kind")
    if kind not in ENFORCE_KINDS:
        return [f"enforce.kind must be one of {', '.join(ENFORCE_KINDS)}"]
    problems = []
    if str(enforce.get("mode") or "block") not in MODES:
        problems.append(f"enforce.mode must be one of {', '.join(MODES)}")
    if kind in COMMAND_KINDS and not enforce.get("cmd"):
        problems.append(f"{kind} enforcement needs a cmd")
    if kind == "grep" and not enforce.get("pattern"):
        problems.append("grep enforcement needs a pattern")
    if kind == "change" and not chunk.requires:
        problems.append("change enforcement needs `require`: the files that must change too, e.g. ['migrations/**']")
    if kind in ("grep", "change") and enforce.get("pattern"):
        try:
            re.compile(str(enforce["pattern"]))
        except (re.error, OverflowError, RecursionError) as exc:
            problems.append(f"{kind} pattern is not a valid regex: {exc}")
    return problems


def _quick(pattern: str) -> bool:
    """Whether a pattern repeats nothing, and so is done with any text at once. One that does can take forever on a few
    words, and `tiffinai build`, the hooks and a form that is being typed in must not wait for that."""
    return not re.search(r"[*+?{]", re.sub(r"\\.|\[[^\]]*\]|\(\?", "", pattern))


def fix_problem(find: str, replace: str, pattern: str) -> tuple[str, str]:
    """Which of a fix's two texts can't be used ("find" or "replace"), and why. Two empty texts if it can work."""
    if not find:
        return "find", "it doesn't say which text to replace"
    for name, value in (("find", find), ("replace", replace)):
        if LINE_BREAK.search(value):
            return name, f"`{name}` has a line break, and a fix changes one line"
    if find == replace:
        return "replace", "it replaces a text with the same text"
    try:
        if _quick(pattern) and re.search(pattern, replace):  # any other: `_fixed` sees it on the line itself
            return "replace", "what it puts there still matches the rule's pattern"
    except (re.error, OverflowError, RecursionError):
        pass  # the rule itself is broken, and says so
    return "", ""


def read_fix(chunk: Chunk) -> tuple[tuple[str, str] | None, str]:
    """A `grep` rule's optional `fix`: the text to find in a flagged line, and the text to put there. With it, what is
    wrong with one that can't be used. That is only worth a warning: the check works the same without it."""
    enforce = chunk.enforce or {}
    if "fix" not in enforce:
        return None, ""
    fix = enforce["fix"]
    if chunk.kind != "grep":
        return None, "only a grep rule can have a fix"
    if not isinstance(fix, dict) or set(fix) != {"find", "replace"} or not all(isinstance(v, str) for v in fix.values()):
        return None, """a fix is two texts, such as {find: "datetime.now(", replace: "clock.now("}"""
    _, problem = fix_problem(fix["find"], fix["replace"], str(enforce.get("pattern") or ""))
    return (None, problem) if problem else ((fix["find"], fix["replace"]), "")


def _fixed(line: str, n: int, fix: tuple[str, str], pattern: re.Pattern[str]) -> LineFix | None:
    """The line put right, or None when that isn't certain: the text to find is not there exactly once, or the rule
    would still flag the line."""
    find, replace = fix
    line = line.removeprefix("\ufeff") if n == 1 else line  # it marks the file, and is no part of the line
    at = line.find(find)
    if at < 0 or at != line.rfind(find) or LINE_BREAK.search(line) or "\ufffd" in line:  # U+FFFD: not read as UTF-8
        return None
    after = line[:at] + replace + line[at + len(find) :]
    return None if after == line or pattern.search(after) else LineFix(line, after)


def targets(chunk: Chunk, changes: list[FileChange]) -> list[FileChange]:
    """The changed files a rule is about."""
    return [c for c in changes if is_about(chunk, c.path) and (chunk.paths or not c.binary)]


def is_about(chunk: Chunk, path: str) -> bool:
    """A rule that names no files is about all of them, except binary ones (see ``targets``) and the rules
    themselves: a rule's own file holds the very text it forbids."""
    return bool(path) and (any_glob(path, chunk.paths) if chunk.paths else not path.startswith(f"{CONTEXT_DIR}/"))


def seen_by(chunk: Chunk, changes: list[FileChange]) -> list[FileChange]:
    """The changes from where a rule stands. What was already in a place it is about is old, wherever in
    that area it moved. What comes in from outside is new to it: a file renamed into the area is looked at
    as a whole, though git shows no line of it as changed."""
    out = []
    for change in changes:
        was, now = is_about(chunk, change.before), bool(targets(chunk, [change]))
        if now and not was and change.before and change.whole and (whole := change.whole()):
            if chunk.paths or not whole.binary:
                out.append(whole)
        elif now:
            hunks = change.hunks if was else [Hunk(h.start, h.added) for h in change.hunks]
            out.append(FileChange(change.path, hunks, change.binary, change.old))
        elif was:
            out.append(FileChange("", [Hunk(h.start, [], h.removed) for h in change.hunks], old=change.before))
    return out


def new_hits(pattern: re.Pattern[str], changes: list[FileChange]) -> list[tuple[FileChange, int, re.Match[str]]]:
    """Where the added lines match, leaving out what was there before: a match on a line that was edited
    in place, and a line that was moved or indented differently. ``changes`` is what ``seen_by`` gives."""
    found: list[tuple[FileChange, int, re.Match[str]]] = []
    moved: Counter[str] = Counter()
    for change in changes:
        for hunk in change.hunks:
            old = [(m[0], line.strip()) for line in hunk.removed if (m := pattern.search(line))]
            for n, line in enumerate(hunk.added, hunk.start):
                if not (m := pattern.search(line)):
                    continue
                same = next((i for i, (text, _) in enumerate(old) if text == m[0]), None)
                if same is None:
                    found.append((change, n, m))
                else:
                    old.pop(same)
            moved.update(line for _, line in old)
    out = []
    for change, n, m in found:
        if moved[m.string.strip()] > 0:
            moved[m.string.strip()] -= 1
        else:
            out.append((change, n, m))
    return out


def matches(chunk: Chunk, lines: Iterable[str]) -> Counter[str]:
    """What a `grep` rule finds in these lines, whoever wrote them."""
    pattern = re.compile(str((chunk.enforce or {})["pattern"]))
    return Counter(m[0] for line in lines if (m := pattern.search(line)))


def _grep(chunk: Chunk, seen: list[FileChange]) -> tuple[list[Violation], Counter[tuple[str, str]]]:
    enforce = chunk.enforce or {}
    message = str(enforce.get("message") or chunk.description or "matches a forbidden pattern")
    pattern, (fix, _) = re.compile(str(enforce["pattern"])), read_fix(chunk)
    by_file: dict[str, list[tuple[int, str]]] = {}
    problems: Counter[tuple[str, str]] = Counter()
    for change, n, m in new_hits(pattern, seen):
        by_file.setdefault(change.path, []).append((n, m.string))
        problems[change.path, m[0]] += 1
    out = []
    for path, lines in by_file.items():
        more = len(lines) - MAX_HITS_PER_FILE
        out += [
            Violation(chunk.id, message, path, n, make_fix=partial(_fixed, line, n, fix, pattern) if fix else None)
            for n, line in lines[:MAX_HITS_PER_FILE]
        ]
        if more > 0:
            out[-1].message += f" (and on {more} more new line{'s' if more > 1 else ''} of this file)"
    return out, problems


def triggered(chunk: Chunk, changes: list[FileChange]) -> tuple[str, int | None] | None:
    """Where a `change` rule's files changed, if they did: the first file, and the first new line that
    matches its pattern, or the first new line at all. None if the rule has nothing to say about it."""
    about = targets(chunk, changes)
    if pattern := (chunk.enforce or {}).get("pattern"):
        hits = new_hits(re.compile(str(pattern)), seen_by(chunk, changes))
        return (hits[0][0].path, hits[0][1]) if hits else None
    if not about:
        return None
    first = about[0]
    return first.path, next((n for n, _ in first.added()), None)


def satisfied(chunk: Chunk, changes: list[FileChange]) -> bool:
    """Did a file the rule requires change too? A file that was only deleted doesn't count."""
    return any(c.path and not c.aside and any_glob(c.path, chunk.requires) for c in changes)


def _change(chunk: Chunk, changes: list[FileChange]) -> tuple[list[Violation], Counter[tuple[str, str]]]:
    where = triggered(chunk, changes)
    if where is None or satisfied(chunk, changes):
        return [], Counter()
    wanted = ", ".join(chunk.requires)
    message = str((chunk.enforce or {}).get("message") or chunk.description or f"This change also needs a change to {wanted}.")
    return [Violation(chunk.id, message, where[0], where[1])], Counter({(where[0], f"no change to {wanted}"): 1})


def _quote(path: str) -> str:
    """A file name as one argument. Contributors choose file names, so one must never become an option
    or a second command."""
    path = f"./{path}" if path.startswith("-") else path
    # cmd.exe takes single quotes for ordinary text. Windows file names can't hold a double quote.
    return f'"{path}"' if os.name == "nt" else shlex.quote(path)


def _new_lines(seen: list[FileChange]) -> dict[str, set[int]]:
    """The new lines of each file, without blocks that were only moved within the area of the rule."""
    gone = Counter(line for c in seen for h in c.hunks for line in h.removed if line.strip())
    out: dict[str, set[int]] = {}
    for change in seen:
        if not change.path:
            continue
        new = out.setdefault(change.path, change.lines)
        for hunk in change.hunks:
            block: list[int] = []
            letters = 0
            for n, line in [*enumerate(hunk.added, hunk.start), (0, None)]:
                if line is not None and (not line.strip() or gone[line] > 0):
                    if line.strip():
                        gone[line] -= 1
                    letters += sum(map(str.isalnum, line))
                    block.append(n)
                    continue
                if letters >= MOVED:
                    new -= set(block)
                else:  # too little to be sure: these count as new, and may still belong to another block
                    gone.update(x for k in block if (x := hunk.added[k - hunk.start]).strip())
                block, letters = [], 0
    return out


# Words of a closing line such as "Found 3 errors in 2 files (checked 5 source files)." With any other word
# in it, a line might be saying that something went wrong, and nobody should have to guess.
_COUNTING = frozenset(
    """found checked total a an the in of and with no all errors error problems problem warnings warning issues issue
    violations violation files file source sources potentially fixable fix fixed option""".split()
)


def _only_counts(line: str) -> bool:
    words = re.findall(r"[^\W\d_]+", line.lower())
    return set(words) <= _COUNTING and (not words or any(c.isdigit() for c in line))


_PLACE = re.compile(r"[:(](\d+)(?:[:,]\d+)?\)?:?\s*(.*)")
_PLACE_IN_BRACKETS = re.compile(r"\(\d+(?:,\d+)?\)\s*:")
_FILE_AND_LINE = re.compile(r"((?:[A-Za-z]:/)?[^:()\"'<>|]+)([:(]\d+.*)")
_ANY_FILE = re.compile(r"\S*[^/.\s]\.[A-Za-z][\w+]{0,9}")


def _is_place(name: str, after: str) -> bool:
    """Whether ``name`` with ``after`` is a line of that file. Code can look just like it: ``run(5)`` is a
    call, also when there is a file called run."""
    return bool(_PLACE.match(after)) and (after[0] == ":" or "." in name or "/" in name or bool(_PLACE_IN_BRACKETS.match(after)))


def _names_a_line(project: Project, line: str, known: list[str]) -> bool:
    """Whether a line starts with a file and a line number: a file the change touched or deleted, one of
    the project's, or a name that can only be a file's. The last finds files that are long gone."""
    if any(line.startswith(name) and _is_place(name, line[len(name) :]) for name in known):
        return True
    if not (m := _FILE_AND_LINE.match(line)):
        return False
    name, after = m[1], m[2]
    try:
        there = (project.root / name).is_file()
    except (OSError, ValueError):  # no such name is possible: it is code
        there = False
    if there:
        return _is_place(name, after)
    sure = re.match(r":\d+(?::|\s|$)", after) or re.match(r":\d+:\d+(?::|\s|$)", after) or _PLACE_IN_BRACKETS.match(after)
    return bool(sure and _ANY_FILE.fullmatch(name))


def read_output(
    project: Project, output: str, paths: Iterable[str], gone: Iterable[str] = ()
) -> tuple[list[tuple[str, int, str]], list[str]]:
    """What a failing tool said: the (file, line, text) of each error in one of ``paths``, as most print it
    (``src/app.py:12: message`` or ``src/app.py(12): message``), and every line that can't be placed.

    An indented line belongs to the error above it, such as the code it is about, unless it names a file
    and a line itself. ``gone`` are the files the change deleted."""
    root = project.root.as_posix().lower() + "/"
    paths = list(paths)
    known = [*paths, *gone]
    placed: list[tuple[str, int, str]] = []
    rest: list[str] = []
    last = rest  # what an indented line belongs to
    for raw in output.splitlines():
        line = raw.strip().replace("\\", "/")
        if line.lower().startswith(root):
            line = line[len(root) :]
        line = line.removeprefix("./")
        for path in paths:
            if line.startswith(path) and _is_place(path, line[len(path) :]) and (m := _PLACE.match(line[len(path) :])):
                placed.append((path, int(m[1]), m[2]))
                last = placed
                break
        else:
            if not line:
                continue
            if raw[0].isspace() and last is placed and not _names_a_line(project, line, known):
                # the code it is about, or more of the message
                path, n, text = placed[-1]
                placed[-1] = (path, n, f"{text}\n{raw.rstrip()}")
            elif placed and _only_counts(line):
                last = rest
            else:
                rest.append(raw.rstrip())
                last = rest
    return placed, rest


def _batches(chunk: Chunk, files: list[FileChange]) -> list[list[FileChange]]:
    """The files in groups that fit on one command line."""
    if "{files}" not in chunk.command:
        return [files]
    out: list[list[FileChange]] = [[]]
    size = 0
    for file in files:
        size += len(file.path) + 3
        if out[-1] and size > COMMAND_LENGTH:
            out.append([])
            size = len(file.path) + 3
        out[-1].append(file)
    return out


def _starts(project: Project, chunk: Chunk) -> dict[str, str] | None:
    """The environment for a rule's command. A program is looked for on the PATH only (see ``trust_only_the_path``), unless
    the command names a batch file or program at the top of the project: that one you saw when you allowed it."""
    own = any("/" not in name and name.lower().endswith((".bat", ".cmd", ".exe", ".com")) for name in named_files(project, chunk))
    return your_environment() if own else None


def _command(
    project: Project, chunk: Chunk, files: list[FileChange], new: dict[str, set[int]], gone: list[str], timeout: int
) -> tuple[list[Violation], list[Violation], Counter[tuple[str, str]], bool]:
    """Everything the rule's command reports: what is the contribution's to fix, and what it found on lines
    that were there before. ``new`` holds the new lines of every changed file. A failure that can't be
    placed in one of them is the contribution's too: nobody can tell that it isn't.

    Then, for counting: the contribution's problems (see ``CheckResult``), and whether the command ran to
    its end."""
    enforce = chunk.enforce or {}
    message = str(enforce.get("message") or chunk.description or f"`{chunk.command}` failed")
    changed = [path for path in new if (project.root / path).is_file()]
    ours: list[Violation] = []
    elsewhere: list[Violation] = []
    problems: Counter[tuple[str, str]] = Counter()
    finished = True
    starts = _starts(project, chunk)
    for batch in _batches(chunk, files):
        cmd = chunk.command.replace("{files}", " ".join(_quote(f.path) for f in batch))
        try:
            proc = subprocess.run(
                cmd, shell=True, cwd=project.root, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=timeout, env=starts,
            )
        except subprocess.TimeoutExpired:
            ours.append(Violation(chunk.id, f"`{chunk.command}` timed out after {timeout}s, so the rest was not checked"))
            finished = False
            break
        if proc.returncode == 0:
            continue
        finished = finished and proc.returncode not in NEVER_RAN
        output = f"{proc.stdout}\n{proc.stderr}"
        placed, rest = read_output(project, output, changed, gone)
        for path, n, text in placed:
            (ours if n in new[path] else elsewhere).append(Violation(chunk.id, f"{message}: {text}" if text else message, path, n))
            if n in new[path]:  # "line too long (93 > 88)" is the same problem when it is 91
                problems[path, re.sub(r"\d+", "#", text.split("\n")[0])] += 1
        if rest or not placed:
            about = "This part of its output names no line of a changed file" if placed else "It names no line of a changed file"
            said = "\n".join(rest) or "(no output)"
            ours.append(Violation(chunk.id, f"{message} (exit code {proc.returncode}). {about}:\n{said}"))
            # What it says can't be told apart, so it is one problem until the command is content: with this file
            # if that is what it was given, and otherwise with the whole project.
            problems[batch[0].path if "{files}" in chunk.command and len(batch) == 1 else "", ""] = 1
    return ours, elsewhere, problems, finished


def check(
    project: Project,
    chunks: list[Chunk],
    changes: list[FileChange],
    may_run: Callable[[Chunk], bool],
    timeout: int = 120,
    scope: str = "all",
) -> CheckResult:
    """Run every enforced rule that is about the changed files. ``may_run`` decides, rule by rule, whether
    a command of the project's may be started on this computer. ``scope`` says what ``changes`` are: "all"
    of a contribution, "some" of it (files were named), or one "edit" of many. Rules about the change as a
    whole (`change`) only run on all of it. After one edit, the file they ask for may simply not be written
    yet, so they wait; when files were named, they say they could not be checked."""
    result = CheckResult()
    partial = scope != "all" or any(c.aside for c in changes)
    for chunk in sorted((c for c in chunks if c.enforced), key=lambda c: c.id):
        about = targets(chunk, changes)
        if not about or (chunk.kind in WHOLE_KINDS and scope == "edit"):
            continue
        if problems := rule_problems(chunk):
            result.notes.append(f"[{chunk.id}] was not checked: {'; '.join(problems)} ({chunk.source})")
            result.unchecked.append(chunk)
            continue
        if chunk.kind in WHOLE_KINDS and partial:
            result.notes.append(f"[{chunk.id}] is about the whole change, so it was not checked: name no files to check it.")
            result.unchecked.append(chunk)
            continue
        result.applied.append(chunk)
        seen = seen_by(chunk, changes)
        if chunk.kind in WHOLE_KINDS:
            found, tally = _change(chunk, changes)
        elif not chunk.command:
            found, tally = _grep(chunk, seen)
            if unread := [f"{c.path} ({c.unread})" for c in about if c.unread]:
                result.unread[chunk.id] = ", ".join(unread)
                result.notes.append(f"[{chunk.id}] could not read {result.unread[chunk.id]}, so it was not checked there.")
                result.unchecked.append(chunk)
        elif may_run(chunk):
            on_disk = [f for f in about if (project.root / f.path).is_file()]
            # An error can also be in a changed file that the rule is not about.
            lines = {c.path: c.lines for c in changes if c.path} | _new_lines(seen)
            gone = [c.before for c in changes if c.before and c.before not in lines]
            found, elsewhere, tally, finished = (
                _command(project, chunk, on_disk, lines, gone, timeout) if on_disk else ([], [], Counter(), False)
            )
            result.elsewhere += elsewhere
            if not finished:
                result.unchecked.append(chunk)
        else:
            result.waiting.append(chunk)
            result.unchecked.append(chunk)
            continue
        result.problems[chunk.id] = tally
        for v in found:
            v.trial = chunk.trial
        result.violations += found
    return result
