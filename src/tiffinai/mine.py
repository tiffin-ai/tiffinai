"""`tiffinai mine`: which review comments keep coming back, turned into draft rules with their evidence.

It reads the inline review comments on a GitHub repository's pull requests, through the GitHub CLI
(`gh`) or from a file saved earlier, and keeps the ones maintainers wrote. A comment counts when it
names code that is on the line it was left on: "use `clock.now()`, not `datetime.now()`" on a line
that calls `datetime.now()` is about `datetime.now()`. Comments about the same code, in two pull
requests or more, are one finding. Each finding gets a pattern, the paths it was seen in, the
reviewers' own words and the pull requests, and `replay` says what the pattern would have flagged.

Most comments name no code: "missing newline at end of file". Comments that share two words or more
(stop words left out, plurals and a few spellings made one), in two pull requests or more, are one
theme. A theme gets no pattern, since there is no code to match: it is shown with the reviewers'
words, the pull requests and the files, and what kind of rule might fit.

Nothing calls a model. Drafts are written as `_`-files, which are never loaded until you rename them,
because the comments are other people's words: read them before an agent does.
"""

from __future__ import annotations

import heapq
import json
import re
import shutil
import subprocess
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath

from .approval import visible
from .project import Project, run_git

MAINTAINERS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
PAGE = 100
REGULAR = 3  # pull requests someone must have commented on to count as a reviewer
QUOTES = 3

# `code` in backticks, or something called: name(), obj.name(), name(args)
_TICKS = re.compile(r"`([^`\n]{2,80})`")
_CALL = re.compile(r"(?<![\w.`])([A-Za-z_][\w]*(?:\.[A-Za-z_]\w*)*)\(")
_FENCE = re.compile(r"```.*?(?:```|\Z)", re.S)
_SUGGESTION = re.compile(r"```suggestion[^\n]*\n(.*?)(?:```|\Z)", re.S)
_NAME = re.compile(r"@?([A-Za-z_][\w]*(?:\.[A-Za-z_]\w*)*)(?:\([^()]*\))?")  # a whole `name`, `obj.name()` or `f(x)`
# Words every language has: a comment about them is about the code around them, not about them.
COMMON = frozenset("""
if else elif for while with import from return none true false null nil undefined def class self this cls
const let var function fn async await try except catch finally new in is not and or pass raise throw yield
lambda static public private protected void int str string bool float list dict set tuple object type
super len range map filter any all args kwargs value key name data result item x y i
""".split())
_GITHUB = re.compile(r"github\.com[:/]+([\w.-]+)/([\w.-]+?)(?:\.git)?/?$")
HOW_TO = "https://github.com/tiffin-ai/tiffinai#turn-a-review-comment-into-a-rule"

# Words that say nothing about what a review comment is about.
STOP = frozenset("""
a an the and or but nor of to in on at for with by from as into onto out up down over under about than then
is are was were be been being am do does did done doing have has had having will would shall should can could
may might must need needs needed i me my we us our you your he she they them their it its this that these those
here there what which who whom whose why how when where if so too very just also only still again even
not no yes don doesn didn isn aren wasn weren won wouldn shouldn couldn cant dont doesnt s t re ve ll d m
please pls nit nitpick maybe perhaps think guess probably actually really quite bit lot little
same like one some any all each every other another more most less least much many few
use using used make made add added adding remove removed get got go let lets see look looks seem seems
thing things way stuff something anything ok okay thanks thank sure good great fine nice lgtm hmm yeah now keep after
instead rather already yet else otherwise
""".split())
# Spellings of the same thing, made one, so that "EOF" and "end of file" share their words.
SAME = {
    "eof": ("end", "file"), "filename": ("file", "name"), "filenames": ("file", "name"),
    "dir": ("folder",), "dirs": ("folder",), "directory": ("folder",), "directories": ("folder",),
    "linebreak": ("newline",), "linebreaks": ("newline",),
}
_WORD = re.compile(r"[a-z][a-z0-9']*")
_URL = re.compile(r"https?://\S+")
WORDS = 12  # a theme is about what a comment says first

# What might check a theme, by the words its comments share: (words, kind, suggestion). The first match wins.
HINTS = (
    (frozenset("newline whitespace trailing indent indentation tab space format formatting formatted "
               "lint linter prettier eslint black ruff typo spelling semicolon quote".split()), "lint",
     "a `lint` or `script` rule: a command such as your formatter or linter, or a small script, "
     "e.g. one that checks each file ends with a newline."),
    (frozenset("commit committed committing gitignore ignore ignored generated transient temporary tmp "
               "artifact".split()), "script",
     "add these files to `.gitignore`, or a `script` rule whose command fails when such files are in `{files}`."),
    (frozenset("missing changelog migration doc docs documentation readme test update updated release "
               "note".split()), "change",
     "a `change` rule, if a file must change with these: when these files change, that one must too."),
)
GUIDANCE = (
    "guidance",
    "guidance in `.context/rules/`: a rule without `enforce`, with `paths` for these files, so agents are told "
    "before they write them; or a `script` rule, if a command can check it.",
)


class MineError(ValueError):
    pass


@dataclass
class Comment:
    pr: int
    path: str
    line: str  # the line of code the comment was left on
    body: str
    day: str
    url: str = ""


@dataclass
class Finding:
    term: str  # the code the comments were about, e.g. datetime.now
    call: bool  # it was called on those lines: datetime.now(
    comments: list[Comment] = field(default_factory=list)
    instead: list[str] = field(default_factory=list)  # what reviewers named alongside it, most often first
    replay: dict | None = None

    @property
    def prs(self) -> list[int]:
        return sorted({c.pr for c in self.comments}, reverse=True)

    @property
    def shown(self) -> str:
        return f"{self.term}()" if self.call else self.term

    @property
    def pattern(self) -> str:
        start = r"(?<![\w.])" if self.term[0].isalpha() or self.term[0] == "_" else ""
        return start + re.escape(self.term) + (r"\(" if self.call else r"\b")

    @property
    def paths(self) -> list[str]:
        return common_paths([c.path for c in self.comments])

    @property
    def rule_id(self) -> str:
        return "no-" + (re.sub(r"[^a-z0-9]+", "-", self.term.lower()).strip("-") or "pattern")

    @property
    def message(self) -> str:
        """The reviewers' own words: the shortest first line that names the code or what to use instead.
        A comment that only suggests a change ("Same as before:") says nothing on its own, so then the
        message says what the change did."""
        named = [self.term, *(t.removesuffix("()") for t in self.instead)]
        lines = [w for c in self.comments if (w := first_line(c.body)) and any(t in w for t in named)]
        if lines:
            words = min(lines, key=len)
            return words if len(words) <= 140 else words[:137].rstrip() + "..."
        if self.instead:
            return f"Use {self.instead[0]} instead of {self.shown}."
        return f"Reviewers asked about {self.shown} here."

    @property
    def counts(self) -> str:
        return f"{plural(len(self.comments), 'comment')} in {plural(len(self.prs), 'pull request')}"

    def to_dict(self) -> dict:
        return {
            "id": self.rule_id, "code": self.shown, "pattern": self.pattern, "paths": self.paths,
            "comments": len(self.comments), "pull_requests": self.prs, "instead": self.instead,
            "first": min(c.day for c in self.comments), "last": max(c.day for c in self.comments),
            "message": self.message, "quotes": [asdict(c) for c in self.comments[:QUOTES]], "replay": self.replay,
        }


@dataclass
class Theme:
    """Comments that say the same thing in other words and name no code: leads, with no pattern."""

    words: list[str]  # what all its comments say, e.g. newline, end, file
    comments: list[Comment] = field(default_factory=list)

    @property
    def prs(self) -> list[int]:
        return sorted({c.pr for c in self.comments}, reverse=True)

    @property
    def counts(self) -> str:
        return f"{plural(len(self.comments), 'comment')} in {plural(len(self.prs), 'pull request')}"

    @property
    def said(self) -> list[str]:
        """The reviewers' first lines, each said once, newest first."""
        seen: dict[str, str] = {}
        for c in self.comments:
            if (w := first_line(c.body)) and w.lower() not in seen:
                seen[w.lower()] = w if len(w) <= 140 else w[:137].rstrip() + "..."
        return list(seen.values())[:QUOTES]

    @property
    def files(self) -> list[str]:
        """The files the comments were left on, most comments first."""
        return [p for p, _ in Counter(c.path for c in self.comments if c.path).most_common()]

    @property
    def hint(self) -> tuple[str, str]:
        """What kind of rule might fit, and how to say it."""
        return next(((kind, text) for words, kind, text in HINTS if words & set(self.words)), GUIDANCE)

    def to_dict(self) -> dict:
        kind, text = self.hint
        return {
            "words": self.words, "comments": len(self.comments), "pull_requests": self.prs, "files": self.files,
            "first": min(c.day for c in self.comments), "last": max(c.day for c in self.comments),
            "said": self.said, "pattern": None, "might_fit": kind, "suggestion": text,
            "quotes": [asdict(c) for c in self.comments[:QUOTES]],
        }


@dataclass
class Mined:
    source: str
    read: int = 0  # comments read
    kept: int = 0  # written by maintainers, not replies or bots
    about_code: int = 0  # naming code on the line they were left on
    findings: list[Finding] = field(default_factory=list)
    themes: list[Theme] = field(default_factory=list)
    least: int = 2  # pull requests a comment had to come back in
    limit: int = 0  # the most comments that were asked for; 0 for no limit

    def to_json(self) -> str:
        return json.dumps({
            "source": self.source, "read": self.read, "kept": self.kept, "about_code": self.about_code,
            "findings": [f.to_dict() for f in self.findings], "themes": [t.to_dict() for t in self.themes],
        }, indent=2)

    @property
    def _in_least(self) -> str:
        return "two pull requests or more" if self.least == 2 else f"{plural(self.least, 'pull request')} or more"

    def _nothing(self) -> list[str]:
        """What to try when nothing came back."""
        if not self.read:
            out = ["There were no review comments to read."]
        elif not self.kept:
            out = ["None was a reviewer's first comment: they were replies, from bots, or by people who don't",
                   "review here. --everyone counts comments by anyone."]
        else:
            out = [f"None of the {plural(self.kept, 'comment')} came back in {self._in_least}, "
                   "by the code it names or in other words."]
        if self.limit and self.read >= self.limit:
            out.append(f"Only the newest {self.limit} were read: read more with --limit.")
        out += ["", "Write the first rule by hand, from a comment you keep writing. The README shows how, in",
                f'"Turn a review comment into a rule": {HOW_TO}']
        return out

    def render(self) -> str:
        out = [
            f"Read {self.read} review comments from {self.source}: {self.kept} by maintainers, "
            f"{self.about_code} about code on the line they were left on."
        ]
        if not self.findings and not self.themes:
            return "\n".join(out + self._nothing())
        if not self.findings:
            out.append(f"None about code came back in {self._in_least}, so no pattern was drafted.")
        for n, f in enumerate(self.findings, 1):
            if n == 1:
                out.append("")
            first, last = min(c.day for c in f.comments), max(c.day for c in f.comments)
            prs = ", ".join(f"#{p}" for p in f.prs[:8]) + (" ..." if len(f.prs) > 8 else "")
            when = first if first == last else f"{first} to {last}"
            out.append(f"{n}. {visible(f.shown)}: {f.counts}, {when} ({prs})")
            out.append(f'   Reviewers said: "{visible(f.message)}"')
            if f.instead:
                out.append(f"   Named instead: {visible(', '.join(f.instead[:3]))}")
            out.append(f"   Pattern: {f.pattern}   Paths: {', '.join(f.paths) or 'all files'}")
            if f.replay:
                r = f.replay
                out.append(
                    f"   Replay: would have flagged {r['flagged']} of the last {r['commits']} commits; "
                    f"{plural(r['today'], 'line')} {'matches' if r['today'] == 1 else 'match'} today."
                )
        if self.findings:
            out.append("")
            out.append("These are leads, not rules. `--write` saves each as a draft in .context/rules/_<id>.md,")
            out.append("which is never loaded until you rename it. Read the quotes, narrow the pattern, then replay it.")
        if self.themes:
            out += ["", "Came back in other words. These name no code, so no pattern was drafted:"]
            for n, t in enumerate(self.themes, 1):
                first, last = min(c.day for c in t.comments), max(c.day for c in t.comments)
                prs = ", ".join(f"#{p}" for p in t.prs[:8]) + (" ..." if len(t.prs) > 8 else "")
                when = first if first == last else f"{first} to {last}"
                files = ", ".join(t.files[:4]) + (" ..." if len(t.files) > 4 else "")
                out.append("")
                out.append(f"{n}. {visible(' '.join(t.words))}: {t.counts}, {when} ({prs})")
                out.append("   Reviewers said: " + "; ".join(f'"{visible(w)}"' for w in t.said))
                out.append(f"   Files: {visible(files) or 'none named'}")
                out.append(f"   Might fit: {t.hint[1]}")
            out += ["", "`--write` saves nothing for these: write the rule by hand. The README shows how, in",
                    f'"Turn a review comment into a rule": {HOW_TO}']
        return "\n".join(out)


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def first_line(body: str) -> str:
    text = _FENCE.sub(" ", body).strip()
    return next((line.strip() for line in text.splitlines() if line.strip()), "")


def commented_line(diff_hunk: str) -> str:
    """GitHub's diff hunk for a review comment ends with the line it was left on."""
    lines = [line for line in (diff_hunk or "").splitlines() if not line.startswith("@@")]
    return lines[-1][1:] if lines else ""


def terms(body: str) -> list[str]:
    """Code the comment names: `in backticks`, or called(). Suggested changes are left out: they show
    the fix, not the problem."""
    text = _FENCE.sub(" ", body)
    found: list[str] = []
    for span in _TICKS.findall(text):
        if m := _NAME.fullmatch(span.strip()):  # `clock.now()`, not a snippet such as `if x is None:`
            found.append(m.group(1))
    found += _CALL.findall(_TICKS.sub(" ", text))
    return list(dict.fromkeys(t for t in found if len(t) >= 3 and t.lower() not in COMMON))


def suggestion(body: str) -> str | None:
    """The code of a suggested change, if the comment has one."""
    m = _SUGGESTION.search(body)
    return m.group(1) if m else None


def _calls(code: str) -> list[str]:
    return list(dict.fromkeys(t for t in _CALL.findall(code) if len(t) >= 3 and t.lower() not in COMMON))


def on_line(term: str, line: str) -> tuple[bool, bool]:
    """Is ``term`` on the line, and is it called there?"""
    m = re.search(r"(?<![\w.])" + re.escape(term) + r"(?![\w])(\s*\()?", line)
    return (bool(m), bool(m and m.group(1)))


def common_paths(paths: list[str]) -> list[str]:
    """One glob that covers where the comments were: the shared folder and, if they agree, the file type."""
    parts = [PurePosixPath(p).parts[:-1] for p in paths]
    shared: list[str] = []
    for level in zip(*parts):
        if len(set(level)) != 1:
            break
        shared.append(level[0])
    suffixes = {PurePosixPath(p).suffix for p in paths}
    tail = f"*{suffixes.pop()}" if len(suffixes) == 1 and "" not in suffixes else "*"
    folder = "/".join(shared[:2])
    if not folder and tail == "*":
        return []
    return [f"{folder}/**/{tail}" if folder else f"**/{tail}"]


def _pr(c: dict) -> int:
    m = re.search(r"/pulls/(\d+)$", c.get("pull_request_url") or "")
    return int(m.group(1)) if m else 0


def parse(raw: list[dict], everyone: bool = False) -> tuple[list[Comment], int]:
    """Comments worth counting, and how many were read. Replies, bots and, unless ``everyone``,
    people who don't review here are left out. A reviewer is a maintainer, as GitHub says, or someone
    who commented on REGULAR pull requests or more: GitHub calls an organisation's members whose
    membership is private contributors."""
    first = [
        c for c in raw
        if not c.get("in_reply_to_id") and (c.get("user") or {}).get("type") != "Bot" and (c.get("body") or "").strip()
    ]
    prs: dict[str, set[int]] = {}
    for c in first:
        prs.setdefault((c.get("user") or {}).get("login") or "", set()).add(_pr(c))
    kept = []
    for c in first:
        login = (c.get("user") or {}).get("login") or ""
        if not (everyone or c.get("author_association") in MAINTAINERS or (login and len(prs[login]) >= REGULAR)):
            continue
        kept.append(Comment(
            pr=_pr(c), path=c.get("path") or "", line=commented_line(c.get("diff_hunk") or ""),
            body=c["body"], day=(c.get("created_at") or "")[:10], url=c.get("html_url") or "",
        ))
    return kept, len(raw)


def group(comments: list[Comment], least: int = 2) -> tuple[list[Finding], int]:
    """Findings that came back in ``least`` pull requests or more, most pull requests first; and how
    many comments named code on their line."""
    by_term: dict[str, Finding] = {}
    named: dict[str, Counter[str]] = {}
    about = 0
    for c in comments:
        names = terms(c.body)
        hit = next(((t, called) for t in names for here, called in [on_line(t, c.line)] if here), None)
        if not hit and (fix := suggestion(c.body)) is not None:
            # "Please use clock.now() here", with a suggested change: what the change takes away is the point.
            before, after = _calls(c.line), _calls(fix)
            if gone := [t for t in before if t not in after]:
                hit = (gone[0], True)
                names = [*names, *(t for t in after if t not in before)]
        if not hit:
            continue
        about += 1
        term, called = hit
        f = by_term.setdefault(term, Finding(term, called))
        f.call = f.call or called
        f.comments.append(c)
        named.setdefault(term, Counter()).update(t for t in names if t != term and not t.startswith(term + "."))
    out = []
    for term, f in by_term.items():
        if len(f.prs) < least:
            continue
        f.instead = [t + ("()" if f.call else "") for t, _ in named[term].most_common(3)]
        f.comments.sort(key=lambda c: c.day, reverse=True)
        out.append(f)
    out.sort(key=lambda f: (-len(f.prs), -len(f.comments), f.term))
    return out, about


def words(body: str) -> list[str]:
    """What a comment's first line says, in order: lower case, no stop words, and plurals and a few
    spellings made one ("files" is "file", "EOF" is "end file")."""
    text = _URL.sub(" ", first_line(body)).lower().replace("`", " ")
    out: list[str] = []
    for w in _WORD.findall(text):
        w = w.removesuffix("'s").replace("'", "")
        for v in SAME.get(w, (w,)):
            if len(v) > 3 and v.endswith("s") and not v.endswith(("ss", "us", "is")):
                v = v[:-1]
            if len(v) >= 2 and v not in STOP:
                out.append(v)
    return list(dict.fromkeys(out))[:WORDS]


def themes(comments: list[Comment], least: int = 2, findings: list[Finding] = ()) -> list[Theme]:
    """Comments that share two words or more, in ``least`` pull requests or more, most pull requests
    first. Comments already in one of ``findings`` stay there. Each comment is in one theme at most: the
    pair of words said in the most pull requests is taken first, with every comment that says it, then
    the next, until no pair is left."""
    taken = {id(c) for f in findings for c in f.comments}
    comments = [c for c in comments if id(c) not in taken]
    said = [words(c.body) for c in comments]
    pairs = [{(a, b) if a < b else (b, a) for i, a in enumerate(ws) for b in ws[i + 1:]} for ws in said]
    where: dict[tuple[str, str], list[int]] = {}
    for i, ps in enumerate(pairs):
        for p in ps:
            where.setdefault(p, []).append(i)

    def rank(pair: tuple[str, str]) -> tuple[int, int, tuple[str, str]]:
        group = [i for i in where[pair] if i in left]
        return (-len({comments[i].pr for i in group}), -len(group), pair)

    left = set(range(len(comments)))
    # A pair's count only goes down as comments are taken, so a stale entry is checked again when it comes up.
    queue = [rank(p) for p, group in where.items() if len({comments[i].pr for i in group}) >= least]
    heapq.heapify(queue)
    out = []
    while queue:
        entry = heapq.heappop(queue)
        now = rank(entry[2])
        if -now[0] < least:
            continue
        if now != entry:
            heapq.heappush(queue, now)
            continue
        group = [i for i in where[entry[2]] if i in left]
        left -= set(group)
        shortest = min(group, key=lambda i: (len(first_line(comments[i].body)), i))
        shared = [w for w in said[shortest] if all(w in said[i] for i in group)]
        out.append(Theme(shared, sorted((comments[i] for i in group), key=lambda c: c.day, reverse=True)))
    out.sort(key=lambda t: (-len(t.prs), -len(t.comments), t.words))
    return out


def github_repo(project: Project) -> str:
    """owner/name of the project on GitHub: `upstream` first, as in a fork, then `origin`."""
    for remote in ("upstream", "origin"):
        if m := _GITHUB.search(run_git(project.root, "remote", "get-url", remote).strip()):
            return f"{m.group(1)}/{m.group(2)}"
    raise MineError("Can't tell which GitHub repository this is. Pass --repo owner/name.")


def fetch(repo: str, limit: int) -> list[dict]:
    """The newest ``limit`` review comments, through the GitHub CLI and the sign-in it already has."""
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        raise MineError(f"{repo!r} is not owner/name.")
    gh = shutil.which("gh")
    if not gh:
        raise MineError("This needs the GitHub CLI (gh), signed in with `gh auth login`. Or pass --from a saved file.")
    out: list[dict] = []
    page = 1
    while len(out) < limit:
        proc = subprocess.run(
            [gh, "api", f"repos/{repo}/pulls/comments?per_page={PAGE}&page={page}&sort=created&direction=desc"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        if proc.returncode != 0:
            raise MineError(f"gh api failed: {(proc.stderr or proc.stdout).strip()[:300]}")
        batch = json.loads(proc.stdout or "[]")
        if not isinstance(batch, list):
            raise MineError("GitHub sent something that isn't a list of comments.")
        out += batch
        if len(batch) < PAGE:
            break
        page += 1
    return out[:limit]


def load(path: Path) -> list[dict]:
    """Comments saved earlier, e.g. with `gh api --paginate repos/OWNER/NAME/pulls/comments > comments.json`.
    Pages that were saved one after another are read as one list."""
    text = path.read_text(encoding="utf-8")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data, decoder, i = [], json.JSONDecoder(), 0
        while i < len(text):
            if text[i].isspace():
                i += 1
                continue
            page, i = decoder.raw_decode(text, i)
            data += page if isinstance(page, list) else [page]
    if not isinstance(data, list):
        raise MineError(f"{path} doesn't hold a list of review comments.")
    return data


def draft(f: Finding) -> str:
    """A draft rule: in trial mode, with the evidence written under it."""
    first, last = min(c.day for c in f.comments), max(c.day for c in f.comments)
    paths = json.dumps(f.paths)
    quotes = "\n".join(
        f"> {visible(first_line(c.body))[:200]}  \n> (#{c.pr}, `{visible(c.path)}`, {c.day})" for c in f.comments[:QUOTES]
    )
    replay = ""
    if f.replay:
        r = f.replay
        replay = f"\nReplay: would have flagged {r['flagged']} of the last {r['commits']} commits; {plural(r['today'], 'line')} {'matches' if r['today'] == 1 else 'match'} today.\n"
    message = visible(f.message).replace("'", "''")
    return f"""---
id: {f.rule_id}
description: Mined from review comments about {f.shown}
paths: {paths}
why: 'TODO: say why. Reviewers asked for this in {plural(len(f.prs), "pull request")}.'
enforce:
  kind: grep
  pattern: '{f.pattern.replace("'", "''")}'
  message: '{message}'
  mode: trial
---
Draft from `tiffinai mine`. Review it, then rename the file without the leading `_` to use it.

Evidence: {f.counts}, {first} to {last}: {", ".join(f"#{p}" for p in f.prs)}.
{replay}
{quotes}
"""


def write_drafts(project: Project, findings: list[Finding]) -> tuple[list[Path], list[Path]]:
    """Write each finding as `.context/rules/_<id>.md`. Files that exist are left alone."""
    folder = project.context_dir / "rules"
    folder.mkdir(parents=True, exist_ok=True)
    written, skipped = [], []
    for f in findings:
        path = folder / f"_{f.rule_id}.md"
        if path.exists() or (folder / f"{f.rule_id}.md").exists():
            skipped.append(path)
            continue
        path.write_text(draft(f), encoding="utf-8", newline="\n")
        written.append(path)
    return written, skipped
