"""`tiffinai check`: does this contribution follow the project's rules?

It compares the work with the project's main branch, runs the rules on what was added, and says what it
could not check. It reads the rules straight from `.context/` and writes nothing in the repository, so
it works in any clone, also one that was never set up for Tiffin AI.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .approval import Approvals, named_files, visible
from .changes import Base, BaseError, FileChange, changes_since, files_under, find_base, whole_file
from .checks import ELSEWHERE, CheckResult, Violation, check, rule_problems, targets
from .chunk import Chunk
from .compile import import_notices, inspect_rules, rejected_line, rule_files, rules_at
from .project import CONTEXT_DIR, Project, run_git

HERE, BASE = "here", "base"
# GitHub runs these with the project's own rights and secrets, on code anyone can send.
PRIVILEGED_EVENTS = ("pull_request_target", "workflow_run", "issue_comment")


class CheckError(ValueError):
    """The check can't be run as asked."""


@dataclass
class Plan:
    """What would be checked, before any of it is."""

    project: Project
    changes: list[FileChange]
    chunks: list[Chunk]
    base: Base | None  # None: whole files were named, so nothing is compared
    rules_from: str  # as people would say it
    whole: bool = False
    trial: bool = False
    notes: list[str] = field(default_factory=list)
    rejected: dict[str, str] = field(default_factory=dict)
    named: bool = False  # only some files and folders were asked about

    @property
    def enforced(self) -> list[Chunk]:
        return [c for c in self.chunks if c.enforced]

    @property
    def commands(self) -> list[Chunk]:
        """The rules that would run a command of the project's on this computer."""
        return [c for c in self.enforced if c.command and not rule_problems(c) and targets(c, self.changes)]


def make_plan(
    project: Project, paths: list[str] | None = None, whole: bool = False, base: str | None = None,
    rules_from: str = HERE, trial: bool = False,
) -> Plan:
    """``paths`` keeps the check to those files and folders. ``whole`` looks at all of each file, not only
    at the added lines. ``rules_from`` is "here" (the files as they are), "base" or a branch or commit."""
    git = project.is_git
    if not git and not (whole and paths):
        raise CheckError("This folder is not a git repository, so there is nothing to compare with. Name files and add --all.")
    against = None
    if git and not (whole and paths):
        against = find_base(project, base)
    if whole and paths:
        names = files_under(project, paths)
        missing = [n for n in names if not (project.root / n).is_file()]
        if missing:
            raise CheckError(f"No such file: {', '.join(missing[:5])}")
    if against:
        changes = changes_since(project, against.commit, paths)
        if whole:
            names = [c.path for c in changes if c.path]
    if whole:
        changes = [f for n in names if (f := whole_file(project, n))]

    notes = []
    if rules_from == HERE:
        rules = inspect_rules(rule_files(project))
        notes.extend(import_notices(project, rules.imports))
        said = "this folder"
        if against and against.branch and _rules_differ(project, against):
            notes.append(
                f"The rules here differ from those on {against.label}, which a pull request is checked with: "
                "add --rules-from base to use those."
            )
    else:
        if not git:
            raise CheckError("--rules-from needs a git repository.")
        source = find_base(project, rules_from) if rules_from != BASE else against or find_base(project, base)
        rules = rules_at(project, source.tip)
        said = source.label if source.label.startswith("commit ") else f"{source.label or source.name} ({source.tip[:7]})"
    return Plan(project, changes, rules.chunks, against, said, whole, trial, notes, rules.rejected, named=bool(paths))


def _rules_differ(project: Project, base: Base) -> bool:
    return bool(
        run_git(project.root, "diff", "--name-only", base.tip, "--", CONTEXT_DIR).strip()
        or run_git(project.root, "ls-files", "--others", "--exclude-standard", "--", CONTEXT_DIR).strip()
    )


def in_ci() -> bool:
    return bool(os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"))


def permission(plan: Plan, allow_commands: bool, home: Path | None = None) -> Callable[[Chunk], bool]:
    """Who may say yes to a project's commands: you, on this computer, or the workflow file in CI."""
    if allow_commands:
        if not in_ci():
            raise CheckError("--allow-commands is for CI. On your own computer, run `tiffinai approve` to see the commands first.")
        if (event := os.environ.get("GITHUB_EVENT_NAME", "")) in PRIVILEGED_EVENTS:
            raise CheckError(
                f"--allow-commands is refused for {event}: it would run a stranger's code with this repository's "
                "rights. Use the pull_request event."
            )
        return lambda _chunk: True
    if in_ci():
        return lambda _chunk: False  # nobody is there to ask, and a saved yes was for another computer
    return Approvals(plan.project, home).allows


@dataclass
class Report:
    plan: Plan
    result: CheckResult

    @property
    def failed(self) -> bool:
        return bool(self.result.blocking) and not self.plan.trial

    @property
    def no_changes(self) -> bool:
        """Nothing to check because nothing changed: a genuine pass, unlike rules that did not apply."""
        return bool(self.plan.enforced) and all(c.aside for c in self.plan.changes)

    @property
    def nothing(self) -> str:
        """Why nothing was checked, if nothing was. Never to be mistaken for a pass."""
        plan = self.plan
        if not plan.enforced:
            return f"no rule in {CONTEXT_DIR}/ has a check (rules from {plan.rules_from})"
        if all(c.aside for c in plan.changes):
            return "there are no changes" + (f" compared with {plan.base.name}" if plan.base else "")
        if not self.result.applied:
            n = len(plan.enforced)
            return f"none of the {n} rules is about the changed files" if n > 1 else "the only rule is not about the changed files"
        if len(self.result.waiting) == len(self.result.applied):
            return "every rule about these files runs a command, and none of them may run yet"
        return ""

    @property
    def nothing_applies(self) -> bool:
        """There are rules with a check, and none is about the changed files: a README edit in a project whose
        rules are about its code. Nothing was checked, and nothing needed to be."""
        return bool(self.plan.enforced) and not self.result.applied

    @property
    def not_checked(self) -> list[str]:
        return [
            *(rejected_line(source, reason) for source, reason in self.plan.rejected.items()),
            *(f"[{c.id}] runs a command that is not allowed yet: {visible(c.command)}" for c in self.result.waiting),
        ]

    @property
    def scope(self) -> str:
        n = len([c for c in self.plan.changes if c.path])
        done = len(self.result.applied) - len(self.result.waiting)
        what = f"{n} file{_s(n)}" if self.plan.whole else f"the new lines of {n} file{_s(n)}"
        against = f" compared with {self.plan.base.name}" if self.plan.base and not self.plan.whole else ""
        return f"{what}{against}, with {done} rule{_s(done)} from {self.plan.rules_from}"


def _s(n: int) -> str:
    return "" if n == 1 else "s"


def run_plan(plan: Plan, may_run: Callable[[Chunk], bool]) -> Report:
    result = check(plan.project, plan.chunks, plan.changes, may_run, scope="some" if plan.named else "all")
    result.notes = [*plan.notes, *result.notes]
    if plan.trial:
        for v in result.violations:
            v.trial = True
    changed = {c.path for c in plan.changes}
    for chunk in result.applied:
        if chunk.command and chunk not in result.waiting and (edited := changed.intersection(named_files(plan.project, chunk))):
            names = ", ".join(sorted(edited))
            result.notes.append(f"[{chunk.id}] runs {names}, which this change edits. Look at that yourself: the rule can't judge it.")
    return Report(plan, result)


# --- saying it ----------------------------------------------------------------------------------------


def summary(report: Report) -> str:
    """One line for the outcome."""
    blocking, trial = len(report.result.blocking), len(report.result.violations) - len(report.result.blocking)
    skipped = len(report.result.waiting) + len(report.plan.rejected)
    rest = f" {skipped} rule{_s(skipped)} could not be checked." if skipped else ""
    if report.nothing:
        return f"Nothing was checked: {report.nothing}.{rest}"
    if blocking:
        text = f"{blocking} problem{_s(blocking)} to fix" + (f", and {trial} from rules on trial" if trial else "")
    elif trial:
        text = f"{trial} problem{_s(trial)} found, from rules on trial: nothing is blocked"
    elif not report.result.elsewhere:
        text = "No new problems"
    else:
        text = "Nothing to fix on your lines"
    if old := len(report.result.elsewhere):
        text += f", and {old} on lines you did not change" if blocking or trial else f", but {old} problem{_s(old)} on lines you did not change"
    return f"{text}. Checked {report.scope}.{rest}"


def _reasons(report: Report) -> dict[str, str]:
    """Why the broken rules exist, once each."""
    why = {c.id: " ".join(c.why.split()) for c in report.plan.chunks}
    return {v.rule_id: why[v.rule_id] for v in (*report.result.violations, *report.result.elsewhere) if why.get(v.rule_id)}


def _how_to_allow() -> str:
    if in_ci():
        return "A maintainer can allow these in the workflow file: allow-commands for the action, --allow-commands for the command."
    return "See the commands and decide with: tiffinai approve"


def _owners(report: Report) -> dict[str, str]:
    """Who answers for each rule that has an owner: the person to ask about its findings."""
    return {c.id: c.owner for c in report.plan.chunks if isinstance(c.owner, str) and c.owner}


def to_text(report: Report) -> str:
    owners = _owners(report)

    def line(v: Violation) -> str:
        owner = f" (owner: {owners[v.rule_id]})" if v.rule_id in owners else ""
        return f"  {visible(str(v) + owner)}"

    lines = [line(v) for v in report.result.blocking]
    if trial := [v for v in report.result.violations if v.trial]:
        lines += ["On trial (reported, not blocking):", *(line(v) for v in trial)]
    if report.result.elsewhere:
        lines += [ELSEWHERE, *(line(v) for v in report.result.elsewhere)]
    lines += [f"Why [{visible(i)}]: {visible(why)}" for i, why in _reasons(report).items()]
    if report.not_checked:
        lines += ["Not checked:", *(f"  {line}" for line in report.not_checked)]
    if report.result.waiting:
        lines.append(f"  {_how_to_allow()}")
    lines += [f"Note: {visible(n)}" for n in report.result.notes]
    return "\n".join([*lines, summary(report)])


def to_json(report: Report) -> str:
    plan = report.plan
    why = {c.id: " ".join(c.why.split()) or None for c in plan.chunks}
    owners = _owners(report)

    def found(violations) -> list[dict]:
        return [{**vars(v), "why": why.get(v.rule_id), "owner": owners.get(v.rule_id)} for v in violations]

    return json.dumps({
        "failed": report.failed,
        "nothing_checked": report.nothing,
        "base": plan.base and {"name": plan.base.name, "commit": plan.base.commit},
        "rules_from": plan.rules_from,
        "files": [c.path for c in plan.changes if c.path],
        "rules": [c.id for c in report.result.applied if c not in report.result.waiting],
        "violations": found(report.result.violations),
        "on_unchanged_lines": found(report.result.elsewhere),
        "not_checked": [
            *({"source": path, "reason": reason} for path, reason in plan.rejected.items()),
            *({"rule_id": c.id, "command": c.command} for c in report.result.waiting),
        ],
        "notes": report.result.notes,
    }, indent=2)


def _escape(text: str, prop: bool = False) -> str:
    """For a GitHub workflow command. File names and messages come from outside, and a line break in one
    would start a command of its own."""
    text = text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return text.replace(":", "%3A").replace(",", "%2C") if prop else text


def _annotation(v: Violation, old: bool = False) -> str:
    where = f"file={_escape(v.file, True)}," + (f"line={v.line}," if v.line else "") if v.file else ""
    text = f"{ELSEWHERE} {v.message}" if old else v.message
    return f"::{'warning' if v.trial or old else 'error'} {where}title={_escape(v.rule_id, True)}::{_escape(visible(text))}"


def github_error(message: str) -> str:
    return f"::error title=Tiffin AI::{_escape(visible(message))}"


def to_github(report: Report) -> str:
    """Annotations on the changed lines, then the outcome. Plain lines are indented: a line that starts
    with :: would be taken for a command."""
    lines = [_annotation(v) for v in report.result.violations]
    lines += [_annotation(v, old=True) for v in report.result.elsewhere]
    lines += [f"::notice title=Not checked::{_escape(line)}" for line in report.not_checked]
    lines += [f"::notice title=Tiffin AI::{_escape(visible(n))}" for n in report.result.notes]
    if report.nothing:
        lines.append(f"::notice title=Tiffin AI::{_escape(summary(report))}")
    return "\n".join([*lines, f"Tiffin AI: {_escape(summary(report))}"])


def _cell(text: str) -> str:
    text = re.sub(r"\s+", " ", visible(text))
    return re.sub(r"([\\`*_{}\[\]<>|#!~@])", r"\\\1", text)


def to_markdown(report: Report) -> str:
    """The page GitHub shows for the run."""
    lines = ["### Project rules", "", _cell(summary(report))]
    owners = _owners(report)
    for title, found in (("", report.result.violations), (ELSEWHERE, report.result.elsewhere)):
        if not found:
            continue
        lines += ["", *([f"**{title}**", ""] if title else []), "| Where | Rule | What to do |", "| --- | --- | --- |"]
        for v in found:
            where = f"{v.file}:{v.line}" if v.file and v.line else v.file or "the change"
            owner = f" (owner: {_cell(owners[v.rule_id])})" if v.rule_id in owners else ""
            lines.append(f"| {_cell(where)} | {_cell(v.rule_id)}{' (on trial)' if v.trial else ''}{owner} | {_cell(v.message)} |")
    if why := _reasons(report):
        lines += ["", "**Why these rules exist**", "", *(f"- {_cell(i)}: {_cell(reason)}" for i, reason in why.items())]
    waiting = report.not_checked
    if report.result.waiting:
        waiting.append(_how_to_allow())
    for title, items in (("Not checked", waiting), ("Notes", report.result.notes)):
        if items:
            lines += ["", f"**{title}**", "", *(f"- {_cell(item)}" for item in items)]
    return "\n".join(lines) + "\n"
