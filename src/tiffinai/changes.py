"""What a contribution changes: the lines it adds and the lines it takes away, compared with a base.

Rules are checked on added lines, so nobody is asked to fix what was there before them. The removed
lines matter too: they show whether a problem is new, or an old one on a line that was moved or edited.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from functools import partial

from .project import CACHE_DIR, Project, git_bytes, run_git

# Spelled out, so a contributor's own git settings can't change what is read.
DIFF = (
    "--unified=0", "--inter-hunk-context=0", "--no-color", "--no-ext-diff", "--no-textconv", "--no-relative",
    "--find-renames", "--ignore-submodules=all", "--src-prefix=a/", "--dst-prefix=b/",
    "--ignore-cr-at-eol",  # an editor that saves Windows line endings has not written every line anew
)
COMMIT_MARK = "\0"  # starts the line that names a commit, in the output of ``git log``


class BaseError(ValueError):
    """There is nothing to compare with."""


@dataclass
class Hunk:
    start: int  # line number of the first added line
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)


@dataclass
class FileChange:
    path: str  # "" for a deleted file
    hunks: list[Hunk] = field(default_factory=list)
    binary: bool = False  # only checked by rules that name such files: a stray zero byte must not hide code
    old: str | None = None  # where it was before: "" for a new file, None if it stayed where it is
    whole: Callable[[], FileChange | None] | None = field(default=None, repr=False, compare=False)  # all of it as it is now
    aside: bool = False  # not asked about, and only here to show what was moved out of it
    unread: str = ""  # why its lines could not be read as text, though they may hold what a rule looks for

    @property
    def before(self) -> str:
        return self.path if self.old is None else self.old

    def added(self) -> Iterator[tuple[int, str]]:
        for hunk in self.hunks:
            yield from enumerate(hunk.added, hunk.start)

    @property
    def lines(self) -> set[int]:
        return {n for n, _ in self.added()}


@dataclass
class Base:
    branch: str  # what people call it: "origin/main", or "" if the project has no main branch
    tip: str  # its newest commit: where the rules for a pull request come from
    commit: str  # where this work left it: what the changes are compared with
    uncommitted: bool = False  # there are no commits of your own yet, only edits

    @property
    def name(self) -> str:
        return "your last commit" if self.uncommitted else self.label

    @property
    def label(self) -> str:
        return f"commit {self.branch[:7]}" if re.fullmatch(r"[0-9a-f]{40,}", self.branch) else self.branch


# --- reading git's diffs ---------------------------------------------------------------------------

_HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_ESCAPE = re.compile(r'\\([abfnrtv"\\]|[0-7]{3})')
_ESCAPES = {"a": "\a", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v", '"': '"', "\\": "\\"}


def _unquote(name: str) -> str:
    """Git puts unusual file names in quotes, with C escapes."""
    name = name.rstrip("\t\r")
    if not (name.startswith('"') and name.endswith('"') and len(name) > 1):
        return name
    raw = _ESCAPE.sub(lambda m: _ESCAPES.get(m[1]) or chr(int(m[1], 8)), name[1:-1])
    try:
        return raw.encode("latin-1").decode("utf-8")  # octal escapes are bytes of UTF-8
    except (UnicodeEncodeError, UnicodeDecodeError):
        return raw


def _binary(names: str) -> FileChange:
    """A binary file in a diff without ``--text``: "/dev/null and b/x", "a/x and /dev/null" or "a/x and b/x". A renamed
    one has its "rename to" line, so here both names are the same, and " and " inside them does no harm."""
    if names.startswith("/dev/null and "):
        return FileChange(_unquote(names[len("/dev/null and ") :])[2:], binary=True, old="")
    if names.endswith(" and /dev/null"):
        return FileChange("", binary=True, old=_unquote(names[: -len(" and /dev/null")])[2:])
    return FileChange(_unquote(names[(len(names) + len(" and ")) // 2 :])[2:], binary=True)


def parse_diff(lines: Iterable[str]) -> Iterator[FileChange]:
    """The file changes in a ``--unified=0`` diff. Hunks are read by their line counts, so a line of
    code that looks like a diff header is never taken for one."""
    change: FileChange | None = None
    hunk: Hunk | None = None
    out = into = 0
    old = ""
    for line in lines:
        if hunk and (out or into):
            if line.startswith("-") and out:
                hunk.removed.append(line[1:].rstrip("\r"))
                out -= 1
            elif line.startswith("+") and into:
                hunk.added.append(line[1:].rstrip("\r"))
                into -= 1
            continue  # anything else here is "\ No newline at end of file"
        if line.startswith("diff --git "):
            if change:
                yield change
            change, hunk, old = None, None, ""
        elif hunk is None and line.startswith("rename from "):
            old = _unquote(line[len("rename from ") :])
        elif hunk is None and line.startswith("rename to "):
            change = FileChange(_unquote(line[len("rename to ") :]), old=old)  # all there is, if nothing else changed
        elif hunk is None and line.startswith("--- "):
            name = _unquote(line[4:])
            old = "" if name == "/dev/null" else name[2:]
        elif hunk is None and line.startswith("+++ "):
            name = _unquote(line[4:])
            # /dev/null is a deleted file: nothing is added to it, but what it held may have moved.
            change = FileChange("" if name == "/dev/null" else name[2:], old=old)
        elif hunk is None and change is None and line.startswith("Binary files ") and line.endswith(" differ"):
            change = _binary(line[len("Binary files ") : -len(" differ")])
        elif change is not None and (m := _HUNK.match(line)):
            out, into = int(m[1] or 1), int(m[3] or 1)
            hunk = Hunk(int(m[2]))
            change.hunks.append(hunk)
    if change:
        yield change


def _text(data: bytes) -> list[str]:
    lines = data.decode("utf-8", "replace").split("\n")  # as git counts lines: not str.splitlines()
    if lines and not lines[-1]:
        lines.pop()
    return [line.rstrip("\r") for line in lines]


UTF16 = (b"\xff\xfe", b"\xfe\xff")
IN_UTF16 = "it is UTF-16, and rules read UTF-8"


def whole_file(project: Project, rel: str) -> FileChange | None:
    """Every line of a file, as if all of it were new. None for a link, a folder or a missing file."""
    path = project.root / rel
    if path.is_symlink() or not path.is_file():
        return None  # a link could point anywhere on this computer
    try:
        data = path.read_bytes()
    except OSError:
        return FileChange(rel, unread="it could not be opened")
    return FileChange(rel, [Hunk(1, _text(data))], binary=b"\0" in data, unread=IN_UTF16 if data.startswith(UTF16) else "")


def _is_utf16(project: Project, rel: str) -> bool:
    try:
        with open(project.root / rel, "rb") as fh:
            return fh.read(2) in UTF16
    except OSError:
        return False


# --- comparing ---------------------------------------------------------------------------------------


def _commit(project: Project, name: str) -> str:
    return run_git(project.root, "rev-parse", "--verify", "--quiet", f"{name}^{{commit}}").strip()


def _main_branch(project: Project) -> str:
    """The branch contributions go to. In a fork, the original project's (``upstream``) comes first."""
    refs = run_git(
        project.root, "for-each-ref", "--format=%(refname:lstrip=1) %(symref:lstrip=2)",
        "refs/remotes/upstream", "refs/remotes/origin", "refs/heads/main", "refs/heads/master",
    )
    known = dict(line.partition(" ")[::2] for line in refs.splitlines())
    for remote in ("upstream", "origin"):
        for name in ("HEAD", "main", "master"):
            if (ref := f"remotes/{remote}/{name}") in known:
                return known[ref] or f"{remote}/{name}"
    return next((name for name in ("main", "master") if f"heads/{name}" in known), "")


def find_base(project: Project, wanted: str | None = None) -> Base:
    """What to compare with: the branch or commit asked for, else the project's main branch, else the
    last commit."""
    head = _commit(project, "HEAD")
    if wanted:
        if wanted.startswith("-"):
            raise BaseError(f"{wanted!r} is not a branch or commit.")
        name = next((n for n in (wanted, f"origin/{wanted}", f"upstream/{wanted}") if _commit(project, n)), "")
        if not name:
            raise BaseError(
                f"There is no branch or commit called {wanted!r} here. You may have to fetch it first "
                "(in GitHub Actions: fetch-depth: 0 for actions/checkout)."
            )
    else:
        name = _main_branch(project)
    if not head:  # nothing has been committed yet: everything is new
        empty = git_bytes(project.root, "hash-object", "-t", "tree", "--stdin").decode().strip()
        return Base("", empty, empty, uncommitted=True)
    if not name:
        return Base("", head, head, uncommitted=True)
    tip = _commit(project, name)
    fork = run_git(project.root, "merge-base", tip, head).strip()
    if not fork:
        raise BaseError(
            f"{name} and this branch have no common history here. If this is a shallow clone, fetch all of it "
            "(git fetch --unshallow, or fetch-depth: 0 in GitHub Actions)."
        )
    return Base(name, tip, fork, uncommitted=fork == head and not wanted)


def changes_since(project: Project, commit: str, paths: list[str] | None = None) -> list[FileChange]:
    """Everything that differs between ``commit`` and the files as they are now, committed or not, and
    new files git doesn't know yet. ``paths`` keeps it to those files and folders. What was taken out of
    other files stays in, marked ``aside``: without it, code moved from there would look new."""
    only = ("--", *paths) if paths else ("--",)
    # --text: otherwise a contribution could hide a file from the checks by calling it binary in .gitattributes.
    diff = git_bytes(
        # autoRefreshIndex: git would write its index to save itself time later. Looking must not write, nor hold the lock.
        project.root, "--literal-pathspecs", "-c", "core.quotePath=false", "-c", "diff.autoRefreshIndex=false", "diff", "--text", *DIFF, commit, "--", check=True
    )
    found = list(parse_diff(diff.decode("utf-8", "replace").split("\n")))
    for change in found:
        change.binary = any("\0" in line for h in change.hunks for line in h.added)
        if change.binary and change.path and _is_utf16(project, change.path):
            change.unread = IN_UTF16
    new = git_bytes(project.root, "--literal-pathspecs", "ls-files", "-z", "--others", "--exclude-standard", *only, check=True)
    for name in new.decode("utf-8", "replace").split("\0"):
        if name and not name.startswith(f"{CACHE_DIR}/") and (change := whole_file(project, name)):
            found.append(_renamed_by_hand(change, found) or change)
    for change in found:
        change.whole = partial(whole_file, project, change.path) if change.path else None
    return [c if not paths or _among(c.path or c.before, paths) else _only_removed(c) for c in found]


def _renamed_by_hand(new: FileChange, found: list[FileChange]) -> FileChange | None:
    """A file git doesn't know yet that holds exactly what a deleted one did: renamed, but not with git."""
    lines = new.hunks[0].added if new.hunks else []
    gone = next((c for c in found if not c.path and len(c.hunks) == 1 and c.hunks[0].removed == lines), None)
    if not lines or gone is None:
        return None
    found.remove(gone)
    return FileChange(new.path, binary=new.binary, old=gone.before)


def _among(path: str, paths: list[str]) -> bool:
    return any(p in ("", ".") or path == p or path.startswith(p.rstrip("/") + "/") for p in paths)


def _only_removed(change: FileChange) -> FileChange:
    return FileChange("", [Hunk(h.start, [], h.removed) for h in change.hunks], old=change.before, aside=True)


def files_under(project: Project, paths: list[str]) -> list[str]:
    """The project's files among ``paths``, with the files of any folder."""
    tracked: list[str] | None = None
    out: dict[str, None] = {}
    for rel in paths:
        if not (project.root / rel).is_dir():
            out[rel] = None
            continue
        if tracked is None:
            tracked = project.tracked_files()
        inside = "" if rel in ("", ".") else rel.rstrip("/") + "/"
        out.update(dict.fromkeys(f for f in tracked if f.startswith(inside)))
    return list(out)


# --- the past ------------------------------------------------------------------------------------------


@dataclass
class PastChange:
    commit: str
    day: str
    subject: str
    files: list[FileChange]


def past_changes(project: Project, n: int, rev: str = "HEAD") -> Iterator[PastChange]:
    """The last ``n`` commits that aren't merges, newest first. A merge repeats what it brings in."""
    log = git_bytes(
        project.root, "-c", "core.quotePath=false", "-c", "log.showSignature=false", "log", f"--max-count={n}", "--no-merges",
        "--patch", *DIFF, "--format=%x00%H%x00%cs%x00%s", rev, "--", check=True,
    ).decode("utf-8", "replace").split("\n")
    marks = _commit_lines(log)
    for k, at in enumerate(marks):
        _, commit, day, subject = log[at].split(COMMIT_MARK, 3)
        end = marks[k + 1] if k + 1 < len(marks) else len(log)
        files = list(parse_diff(log[at + 1 : end]))
        for change in files:
            change.whole = partial(_file_at, project, commit, change.path) if change.path else None
        yield PastChange(commit, day, subject, files)


def _file_at(project: Project, commit: str, path: str) -> FileChange:
    data = git_bytes(project.root, "cat-file", "blob", f"{commit}:{path}")
    return FileChange(path, [Hunk(1, _text(data))], binary=b"\0" in data)


def _commit_lines(log: list[str]) -> list[int]:
    """Where each commit starts. Lines inside a hunk start with + or -, so they can't look like one."""
    return [i for i, line in enumerate(log) if line.startswith(COMMIT_MARK) and line.count(COMMIT_MARK) >= 3]

