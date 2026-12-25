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

from .chunk import Chunk
from .compile import inspect_rules, review_date, rule_files
from .project import CONTEXT_DIR, Project
from .templates import Template

RULES_DIR = f"{CONTEXT_DIR}/rules"
ID = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")


class DraftError(ValueError):
    """What people asked for can't be a rule; the message says why and what to do."""


def literal_pattern(text: str) -> str:
    """A regular expression that finds ``text`` as written. A call written ``name()`` finds the call with
    any arguments, and a name at either end must be the whole name: ``datetime.now()`` is not found in
    ``mydatetime.now()`` or ``x.datetime.now()``."""
    text = text.strip()
    if not text:
        raise DraftError("Say what to look for.")
    core = text[:-1] if text.endswith("()") and len(text) > 2 else text
    pattern = re.escape(core)
    if re.match(r"\w", core):
        pattern = r"(?<![\w.])" + pattern
    if re.search(r"\w$", core):
        pattern += r"(?!\w)"
    return pattern


def check_pattern(pattern: str) -> str:
    try:
        compiled = re.compile(pattern)
    except (re.error, OverflowError, RecursionError) as error:
        raise DraftError(f"{pattern!r} is not a valid regular expression: {error}") from None
    if compiled.search(""):
        raise DraftError(f"{pattern!r} matches an empty line, so it would flag every new line. Make it more specific.")
    return pattern


def slug(text: str) -> str:
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", text.lower())).strip("-")[:50].strip("-")


def suggest_id(avoid: str = "", instead: str = "") -> str:
    if instead and (name := slug(instead.split("(")[0])):
        return f"use-{name}"
    return f"no-{slug(avoid.split('(')[0]) or 'pattern'}"


def clean_paths(paths: list[str]) -> list[str]:
    """Globs relative to the project, with / between folders."""
    out = []
    for raw in paths:
        for part in raw.split(","):
            glob = part.strip().replace("\\", "/").removeprefix("./")
            if not glob:
                continue
            if glob.startswith("!"):
                raise DraftError(f"{glob!r}: paths can't leave files out. Name only the files the rule is about.")
            if glob.startswith("/") or re.match(r"[A-Za-z]:", glob) or ".." in glob.split("/"):
                raise DraftError(f"{part.strip()!r} is not inside the project. Write paths from the project's top folder, such as app/**/*.py.")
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
            if self.trial:
                enforce["mode"] = "trial"
            meta["enforce"] = enforce
        head = yaml.dump(meta, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=1000, default_flow_style=False)
        return f"---\n{head}---\n{self.body.strip()}\n"


@dataclass
class Checked:
    chunk: Chunk
    warnings: list[str]


def validate(project: Project, draft: Draft, tracked: list[str] | None = None) -> Checked:
    """The draft as `tiffinai build` would read it, next to the project's other rules. Raises on what would
    make it a broken rule; returns what is only worth a warning. ``tracked``: the project's files, if already listed."""
    if not ID.fullmatch(draft.id):
        raise DraftError(f"{draft.id!r} can't be a rule id: use lowercase letters, digits and dashes, such as use-clock.")
    if not draft.why.strip():
        raise DraftError("Say why the rule matters: it is shown with every finding.")
    if draft.kind and not draft.message.strip():
        raise DraftError("Say what to do instead: it is the message of every finding.")
    if draft.kind == "grep" and not draft.pattern:
        raise DraftError("A rule that looks for something needs a pattern or a literal.")
    if draft.kind == "change" and not draft.require:
        raise DraftError("Say which files must change too (--require), such as migrations/**.")
    if draft.pattern:
        check_pattern(draft.pattern)
    if draft.review_by and review_date(draft.review_by) is None:
        raise DraftError(f"{draft.review_by!r} is not a date written YYYY-MM-DD, such as 2027-06-30.")
    if (project.root / draft.rel).exists():
        raise DraftError(f"{draft.rel} already exists. Choose another id, or edit that file.")
    existing = rule_files(project)
    tracked = project.tracked_files() if tracked is None else tracked
    result = inspect_rules({**existing, draft.rel: draft.text().encode("utf-8")}, tracked)
    if draft.rel in result.rejected:
        reason = result.rejected[draft.rel]
        if "used 2 times" in reason or "is used" in reason:
            raise DraftError(f"Another rule already has the id {draft.id!r}. Choose another id.")
        raise DraftError(f"The rule would not be valid: {reason}")
    chunk = next(c for c in result.chunks if c.source == draft.rel)
    prefix = f"warning: {draft.rel}: "
    warnings = [w.removeprefix(prefix) for w in result.warnings if w.startswith(prefix)]
    if not tracked and draft.paths:
        warnings.append("this project has no files yet, so its paths could not be checked")
    return Checked(chunk, warnings)


def save(project: Project, draft: Draft) -> Path:
    """Write the rule, never over another file, and leave nothing behind if writing fails."""
    path = project.root / draft.rel
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(path, "x", encoding="utf-8", newline="\n") as fh:
            fh.write(draft.text())
    except FileExistsError:
        raise DraftError(f"{draft.rel} already exists. Choose another id, or edit that file.") from None
    except OSError:
        path.unlink(missing_ok=True)
        raise
    return path
