"""`tiffinai rule add`: a rule file written from answers, not by hand.

The file is the same Markdown and YAML as any rule. It is written with a YAML library, so whatever people
type is quoted as it must be, then read back and checked with the same validation as `tiffinai build`
before it is saved. Only `grep`, `change` and guidance rules are written here: a rule that runs a command
needs a person to read the command, so it is written by hand and allowed with `tiffinai approve`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .checks import fix_problem
from .chunk import Chunk, parse_text
from .compile import inspect_rules, path_problems, review_date, rule_files
from .project import CONTEXT_DIR, Project
from .templates import Template

RULES_DIR = f"{CONTEXT_DIR}/rules"
ID = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")


class DraftError(ValueError):
    """What people asked for can't be a rule; the message says why and what to do. ``field``: which of an editor's
    fields it is about (see ``editor.fields_of``), or "" when it is none in particular."""

    def __init__(self, message: str, field: str = ""):
        super().__init__(message)
        self.field = field


def literal_pattern(text: str) -> str:
    """A regular expression that finds ``text`` as written. A call written ``name()`` finds the call with
    any arguments, and a name at either end must be the whole name: ``datetime.now()`` is not found in
    ``mydatetime.now()`` or ``x.datetime.now()``."""
    text = text.strip()
    if not text:
        raise DraftError("Say what to look for.", "literal")
    core = text[:-1] if text.endswith("()") and len(text) > 2 else text
    pattern = re.escape(core)
    if re.match(r"\w", core):
        pattern = r"(?<![\w.])" + pattern
    if re.search(r"\w$", core):
        pattern += r"(?!\w)"
    return pattern


def literal_of(pattern: str) -> str:
    """The text that ``literal_pattern`` makes this pattern from, or "" for a pattern someone wrote."""
    core = pattern.removeprefix(r"(?<![\w.])").removesuffix(r"(?!\w)")
    text = re.sub(r"\\(.)", r"\1", core, flags=re.DOTALL)
    for literal in ([text + ")"] if text.endswith("(") else []) + [text]:
        if literal.strip() and literal_pattern(literal) == pattern:
            return literal
    return ""


def check_pattern(pattern: str) -> str:
    try:
        compiled = re.compile(pattern)
    except (re.error, OverflowError, RecursionError) as error:
        raise DraftError(f"{pattern!r} is not a valid regular expression: {error}", "pattern") from None
    if compiled.search(""):
        raise DraftError(f"{pattern!r} matches an empty line, so it would flag every new line. Make it more specific.", "pattern")
    return pattern


def slug(text: str) -> str:
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", text.lower())).strip("-")[:50].strip("-")


def suggest_id(avoid: str = "", instead: str = "") -> str:
    if instead and (name := slug(instead.split("(")[0])):
        return f"use-{name}"
    return f"no-{slug(avoid.split('(')[0]) or 'pattern'}"


def clean_paths(paths: list[str], field: str = "paths") -> list[str]:
    """Globs relative to the project, with / between folders. ``field``: what they were given as, for an error."""
    out = []
    for raw in paths:
        for part in re.split(r",(?![^{}]*\})", raw):  # not at a comma inside {js,ts}
            glob = part.strip().replace("\\", "/").removeprefix("./")
            if not glob:
                continue
            if glob.startswith("!"):
                raise DraftError(f"{glob!r}: paths can't leave files out. Name only the files the rule is about.", field)
            if glob.startswith("/") or re.match(r"[A-Za-z]:", glob) or ".." in glob.split("/"):
                raise DraftError(
                    f"{part.strip()!r} is not inside the project. Write paths from the project's top folder, such as app/**/*.py.", field
                )
            out.append(glob)
    return out


class _Dumper(yaml.SafeDumper):
    """Lists on one line, as rules are written by hand: paths: ["app/**/*.py"]."""


_Dumper.add_representer(list, lambda dumper, data: dumper.represent_sequence("tag:yaml.org,2002:seq", data, flow_style=True))


@dataclass
class Draft:
    id: str
    description: str
    why: str
    body: str
    paths: list[str] = field(default_factory=list)
    kind: str = ""  # grep, change, or "" for guidance
    pattern: str = ""
    require: list[str] = field(default_factory=list)
    message: str = ""
    trial: bool = True
    owner: str = ""
    review_by: str = ""
    fix_find: str = ""  # for a grep rule: this text, once on a flagged line,
    fix_replace: str = ""  # can be replaced with this one, in an editor

    @classmethod
    def from_template(cls, template: Template) -> "Draft":
        return cls(
            id=template.id, description=template.description, why=template.why, body=template.body,
            paths=list(template.paths), kind=template.kind, pattern=template.pattern, require=list(template.require),
            message=template.message, trial=template.mode == "trial",
        )

    @property
    def rel(self) -> str:
        return f"{RULES_DIR}/{self.id}.md"

    def text(self) -> str:
        meta: dict = {"id": self.id, "description": self.description}
        if self.paths:
            meta["paths"] = list(self.paths)
        meta["why"] = self.why
        if self.owner:
            meta["owner"] = self.owner
        if self.review_by:
            meta["review_by"] = self.review_by
        if self.kind:
            enforce: dict = {"kind": self.kind}
            if self.pattern:
                enforce["pattern"] = self.pattern
            if self.kind == "change":
                enforce["require"] = list(self.require)
            enforce["message"] = self.message
            if self.fix_find:
                enforce["fix"] = {"find": self.fix_find, "replace": self.fix_replace}
            if self.trial:
                enforce["mode"] = "trial"
            meta["enforce"] = enforce
        head = yaml.dump(meta, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=1000, default_flow_style=False)
        return f"---\n{head}---\n{self.body.strip()}\n"


@dataclass
class Checked:
    chunk: Chunk
    warnings: list[str]


def _check_fix(draft: Draft) -> None:
    if not draft.fix_find and not draft.fix_replace:
        return
    if draft.kind != "grep":
        raise DraftError("Only a rule that looks for something on new lines can have a fix. Leave the fix out.", "fix_find")
    which, problem = fix_problem(draft.fix_find, draft.fix_replace, draft.pattern)
    if problem:
        raise DraftError(f"The fix can't work: {problem}.", f"fix_{which}")


def _check_same_id(draft: Draft, source: str, data: bytes | None) -> None:
    """A rule that is changed keeps its id: other rules' links and what was counted for it go by that."""
    if data is None:
        raise DraftError(f"There is no rule file {source} to change.")
    try:
        was = parse_text(data.decode("utf-8"), source).id
    except (ValueError, TypeError, yaml.YAMLError):
        raise DraftError(f"{source} can't be read as a rule. Correct the file first.") from None
    if was != draft.id:
        raise DraftError(f"The id must stay {was!r}: links to the rule and its past results go by it. For another id, make a new rule.", "id")


def validate(project: Project, draft: Draft, tracked: list[str] | None = None, replaces: str = "") -> Checked:
    """The draft as `tiffinai build` would read it, next to the project's other rules. Raises on what would
    make it a broken rule; returns what is only worth a warning. ``tracked``: the project's files, if already listed.
    ``replaces``: the rule file, from the project's root, that the draft is a new version of."""
    rel = replaces or draft.rel
    if not ID.fullmatch(draft.id):
        raise DraftError(f"{draft.id!r} can't be a rule id: use lowercase letters, digits and dashes, such as use-clock.", "id")
    if not draft.why.strip():
        raise DraftError("Say why the rule matters: it is shown with every finding.", "why")
    if draft.kind and not draft.message.strip():
        raise DraftError("Say what to do instead: it is the message of every finding.", "message")
    if draft.kind == "grep" and not draft.pattern:
        raise DraftError("A rule that looks for something needs a pattern or a literal.", "pattern")
    if draft.kind == "change" and not draft.require:
        raise DraftError("Say which files must change too, such as migrations/**.", "require")
    if draft.pattern:
        check_pattern(draft.pattern)
    _check_fix(draft)
    if draft.review_by and review_date(draft.review_by) is None:
        raise DraftError(f"{draft.review_by!r} is not a date written YYYY-MM-DD, such as 2027-06-30.", "review_by")
    existing = rule_files(project)
    if replaces:
        _check_same_id(draft, replaces, existing.get(replaces))
    elif (project.root / rel).exists():
        raise DraftError(f"{rel} already exists. Choose another id, or edit that file.", "id")
    tracked = project.tracked_files() if tracked is None else tracked
    # Without the files: only the draft's own paths are looked at, below. A form asks for this at every key.
    result = inspect_rules({**existing, rel: draft.text().encode("utf-8")})
    if rel in result.rejected:
        reason = result.rejected[rel]
        if "used 2 times" in reason or "is used" in reason:
            raise DraftError(f"Another rule already has the id {draft.id!r}. Choose another id.", "id")
        raise DraftError(f"The rule would not be valid: {reason}", "text" if "no body" in reason else "")
    chunk = next(c for c in result.chunks if c.source == rel)
    prefix = f"warning: {rel}: "
    warnings = [*path_problems(chunk, tracked), *(w.removeprefix(prefix) for w in result.warnings if w.startswith(prefix))]
    if not tracked and draft.paths:
        warnings.append("this project has no files yet, so its paths could not be checked")
    return Checked(chunk, warnings)


def save(project: Project, draft: Draft) -> Path:
    """Write the rule, never over another file, and leave nothing behind if writing fails."""
    path = project.root / draft.rel
    if path.parent.resolve() != project.root.resolve() / RULES_DIR:
        raise DraftError(f"{RULES_DIR} is a link, and rules are not read through links. Make it a folder of the project.")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(path, "x", encoding="utf-8", newline="\n") as fh:
            fh.write(draft.text())
    except FileExistsError:
        raise DraftError(f"{draft.rel} already exists. Choose another id, or edit that file.", "id") from None
    except OSError:
        path.unlink(missing_ok=True)
        raise
    return path
