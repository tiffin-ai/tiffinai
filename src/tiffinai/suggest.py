"""`tiffinai suggest`: checks drafted from the rules a project already wrote for its agents.

Tiffin AI has no model, and people word rules in too many ways for a script to find them. So the user's own
agent reads the instructions and drafts the checks; this module says how, then tests each draft: the rule must
be in the instructions, its examples must come out right, and past commits show how often it would have fired.
The person picks which to keep, and those start on trial. Nothing is saved before that.
"""

from __future__ import annotations

import json
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from .approval import visible
from .authoring import Draft, DraftError, clean_paths, literal_pattern, save, slug, validate
from .changes import PastChange, past_changes
from .chunk import Chunk
from .compile import inspect_rules, rule_files
from .importer import _norm, find_sources
from .project import CONTEXT_DIR, Project, run_git
from .replay import Replay, ReplayError, in_code_now, replay
from .text import any_glob, estimate_tokens

COPILOT = ".github/copilot-instructions.md"
FROZEN = r"^.*\S.*$"  # the whole line, so that a line edited in place counts as new
MAX_DRAFTS = 50
FILES_SHOWN = 20
KEYS = {"id", "quote", "literal", "pattern", "frozen", "paths", "require", "message", "why", "bad", "good"}


class SuggestError(ValueError):
    """The drafts can't be read, or what was asked for can't be done; the message says why."""


@dataclass
class Suggestion:
    id: str
    quote: str
    problem: str = ""  # why it can't be offered; "" when it can
    source: str = ""  # the instruction file with the rule
    draft: Draft | None = None
    chunk: Chunk | None = None
    warnings: list[str] = field(default_factory=list)
    past: Replay | None = None


@dataclass
class Suggestions:
    checks: list[Suggestion]
    guidance: list[tuple[str, str]]  # rules that stay guidance: the rule, and why it can't be checked

    @property
    def offered(self) -> list[Suggestion]:
        return [s for s in self.checks if not s.problem]

    @property
    def refused(self) -> list[Suggestion]:
        return [s for s in self.checks if s.problem]


def instruction_files(project: Project) -> dict[str, str]:
    """The project's instructions for agents. A file with the same text as an earlier one, such as a CLAUDE.md that
    links to AGENTS.md, is left out, and so is a link to a file outside the project."""
    tracked = project.tracked_files()
    out: dict[str, str] = {}
    root = project.root.resolve()
    for rel in [*find_sources(project, tracked), *(f for f in tracked if f == COPILOT)]:
        path = project.root / rel
        try:
            text = path.read_text(encoding="utf-8", errors="replace") if path.resolve().is_relative_to(root) else ""
        except OSError:
            continue
        if text.strip() and text not in out.values():
            out[rel] = text
    return out


def drafts_file(project: Project) -> str:
    """Where the agent writes its drafts: the project's cache, which git ignores, or a temporary folder before `init`."""
    if project.cache_dir.is_dir():
        return project.rel(project.cache_dir / "drafts.json")
    return (Path(tempfile.gettempdir()) / f"tiffinai-drafts-{slug(project.root.name) or 'project'}.json").as_posix()


EXAMPLE = [
    {
        "id": "no-ts-ignore",
        "quote": "Never use `@ts-ignore`",
        "pattern": "@ts-ignore\\b",
        "paths": ["src/**/*.ts", "src/**/*.tsx"],
        "message": "Fix the type instead of using @ts-ignore.",
        "bad": ["// @ts-ignore"],
        "good": ["// @ts-expect-error: the library has no types"],
    },
    {
        "id": "schema-needs-backup-list",
        "quote": "When you change `schema.sql`, update `backup/tables.go`",
        "paths": ["db/schema.sql"],
        "pattern": "CREATE TABLE|DROP TABLE",
        "require": ["backup/tables.go"],
        "message": "Added or removed a table? Update backup/tables.go.",
        "bad": ["CREATE TABLE notes ("],
        "good": ["-- a comment"],
    },
    {
        "id": "vendor-is-frozen",
        "quote": "Don't touch `third_party/`",
        "frozen": True,
        "paths": ["third_party/**"],
        "message": "third_party/ is not edited here.",
    },
]


def existing_checks(project: Project) -> list[Chunk]:
    return [c for c in inspect_rules(rule_files(project)).chunks if c.enforced and c.source.startswith(f"{CONTEXT_DIR}/")]


def brief(project: Project, files: dict[str, str]) -> str:
    """What the agent is asked to do."""
    where = drafts_file(project)
    listed = [f"- {visible(rel)} (about {estimate_tokens(text):,} tokens)" for rel, text in list(files.items())[:FILES_SHOWN]]
    if len(files) > FILES_SHOWN:
        listed.append(f"- and {len(files) - FILES_SHOWN} more, in subfolders")
    have = ", ".join(visible(c.id) for c in existing_checks(project))
    example = json.dumps({"checks": EXAMPLE, "guidance": [{"quote": "Keep functions small", "reason": "needs judgment"}]}, indent=2)
    return f"""(For people: this is written for your coding agent. Ask it: "Run `tiffinai suggest` and follow it.")

# Turn this project's written rules into checks

Tiffin AI can check the lines a change adds, without a model. Read the project's instructions, find the rules that such a check can decide, and draft one check for each. The person you work for picks which to keep.

Instructions to read:
{chr(10).join(listed)}

Checked already: {have or "nothing"}

## What a check can do

- **Stop text on new lines.** "Never use X", "use Y, not X", "don't import A in folder B". Give `pattern`, a Python regular expression searched in one line at a time, or `literal`, text to find as written.
- **Ask for another file.** "When you change X, update Y". Give `paths` and `require`. It fires on every change to `paths`, also a small one, so add a `pattern` for the lines that really need the other file.
- **Freeze files.** "Don't touch X". Give `frozen: true` and `paths`. Not for files that a command builds and people commit: the check can't tell a rebuild from an edit.

`paths` are globs from the project's top folder. They can't leave files out, so for "not in tests" name the source folders.

## What to leave out

- What the project's linter, formatter, type checker, tests or CI already stop. Look at their configuration first.
- What needs judgment, or the structure of the code rather than its text.
- Rules about commands, commits and pull requests. These checks only see files.
- Rules that aren't written in the instructions. Don't add your own.

Expect few: most projects have one to three such rules, some none. A wrong check costs more trust than a missing one, so leave out what you doubt.

## Steps

1. Write the drafts to `{where}`, in the format below. Copy `quote` word for word from the instructions. `bad` holds lines that break the rule and `good` similar lines that don't; both are tried. Under `guidance`, list the other real rules, each with a short reason why it can't be checked.
2. Run `tiffinai suggest --drafts {where}`. It tests every draft, shows which of the last 200 commits it would have flagged, and saves nothing. Correct or drop what it refuses. Read what past commits it flags: if those lines were fine, narrow the check or drop it.
3. Show the person each check that is left: the rule, and what it would have flagged. Say how many rules stay guidance. Ask which checks to add, and wait for the answer.
4. For the ones they pick, run `tiffinai suggest --drafts {where} --add <id>` (repeat `--add` for each). They start on trial: they report, and block nothing. Don't commit unless asked.

## Format

```json
{example}
```"""


# --- testing the drafts ---------------------------------------------------------------------------------


def read_drafts(text: str) -> tuple[list[dict], list[tuple[str, str]]]:
    try:
        data = json.loads(text)
    except ValueError as error:
        raise SuggestError(f"The drafts are not valid JSON: {error}") from None
    if isinstance(data, list):
        data = {"checks": data}
    checks = data.get("checks") if isinstance(data, dict) else None
    if not isinstance(checks, list) or not all(isinstance(c, dict) for c in checks):
        raise SuggestError('The drafts need a list called "checks", with one object for each check.')
    if len(checks) > MAX_DRAFTS:
        raise SuggestError(f"{len(checks)} drafts are too many to look at. Keep the best {MAX_DRAFTS} or fewer.")
    rest = data.get("guidance") or []
    if not isinstance(rest, list):
        raise SuggestError('"guidance" must be a list.')
    guidance = [(str(g.get("quote", "")), str(g.get("reason", ""))) if isinstance(g, dict) else (str(g), "") for g in rest]
    return checks, guidance


def _texts(raw: dict, key: str) -> list[str]:
    """One text or a list of them. Empty ones count as not given."""
    value = raw.get(key)
    items = value if isinstance(value, list) else [] if value is None else [value]
    if not all(isinstance(i, str) for i in items):
        raise DraftError(f"`{key}` must be a text, or a list of texts.")
    return [i for i in items if i.strip()]


def _text(raw: dict, key: str) -> str:
    items = _texts(raw, key)
    if len(items) > 1:
        raise DraftError(f"`{key}` must be one text.")
    return items[0].strip() if items else ""


def _found_in(quote: str, files: dict[str, str]) -> str:
    """The instruction file with these words, whatever its line breaks and emphasis."""
    words = _norm(quote)
    if len(words) < 8:
        raise DraftError("`quote` is too short to find the rule. Copy the whole rule from the instructions.")
    for rel, text in files.items():
        if f" {words} " in f" {_norm(text)} ":
            return rel
    raise DraftError("`quote` is not in the project's instructions. Copy it word for word; don't add rules of your own.")


def _try_examples(pattern: str, bad: list[str], good: list[str]) -> None:
    if not bad or not good:
        raise DraftError("Give `bad`, a line that breaks the rule, and `good`, a similar line that doesn't.")
    compiled = re.compile(pattern)

    def hit(example: str) -> bool:
        return any(compiled.search(line) for line in example.splitlines())

    if missed := next((b for b in bad if not hit(b)), None):
        raise DraftError(f"The check misses its own `bad` example: {missed.strip()[:120]!r}")
    if wrong := next((g for g in good if hit(g)), None):
        raise DraftError(f"The check flags its own `good` example: {wrong.strip()[:120]!r}")


def _to_draft(raw: dict, files: dict[str, str]) -> tuple[Draft, str]:
    if unknown := sorted(set(raw) - KEYS):
        raise DraftError(f"Unknown field: {', '.join(unknown)}. The fields are {', '.join(sorted(KEYS))}.")
    quote, message = _text(raw, "quote"), _text(raw, "message")
    if not quote:
        raise DraftError("Give `quote`: the rule, word for word from the instructions.")
    source = _found_in(quote, files)
    literal, pattern, frozen = _text(raw, "literal"), _text(raw, "pattern"), raw.get("frozen") is True
    paths, require = clean_paths(_texts(raw, "paths")), clean_paths(_texts(raw, "require"))
    if (bool(literal) + bool(pattern) + frozen) > 1:
        raise DraftError("Give one of `pattern`, `literal` and `frozen`, not more.")
    if frozen and require:
        raise DraftError("`frozen` files can't be changed at all, so `require` doesn't go with it.")
    if not (literal or pattern or frozen or require):
        raise DraftError("Say what to check: `pattern`, `literal`, `require` or `frozen`.")
    if not paths and not require:
        raise DraftError("Give `paths`: the files the rule is about. Without them the check also reads the instructions themselves.")
    looks_for = FROZEN if frozen else literal_pattern(literal) if literal else pattern
    said = re.sub(r"\s+", " ", quote)
    draft = Draft(
        id=_text(raw, "id"),
        description=said if len(said) <= 100 else said[:97].rstrip() + "...",
        why=_text(raw, "why") or f'{source} says: "{said}"',
        body=f"{said}\n\nFrom {source}.",
        paths=paths,
        kind="change" if require else "grep",
        pattern=looks_for,
        require=require,
        message=message,
        trial=True,
    )
    return draft, source


def _same_check(chunk: Chunk, others: list[Chunk]) -> Chunk | None:
    def key(c: Chunk):
        e = c.enforce or {}
        return c.kind, e.get("pattern"), sorted(c.requires), sorted(c.paths)

    return next((o for o in others if o.id != chunk.id and key(o) == key(chunk)), None)


def _one(project: Project, raw: dict, files: dict[str, str], tracked: list[str], checks: list[Chunk]) -> Suggestion:
    out = Suggestion(id=str(raw.get("id") or "(no id)"), quote=str(raw.get("quote") or ""))
    try:
        draft, out.source = _to_draft(raw, files)
        checked = validate(project, draft, tracked)  # the id, the pattern, and all that `tiffinai build` looks at
        if draft.pattern and draft.pattern != FROZEN:
            _try_examples(draft.pattern, _texts(raw, "bad"), _texts(raw, "good"))
        if draft.paths and not any(any_glob(f, draft.paths) for f in tracked):
            raise DraftError(f"No file of the project matches its paths: {', '.join(draft.paths)}")
        if other := _same_check(checked.chunk, checks):
            raise DraftError(f"The rule {other.id} checks this already.")
    except DraftError as error:
        out.problem = str(error)
        return out
    out.draft, out.chunk, out.warnings = draft, checked.chunk, checked.warnings
    return out


def test_drafts(project: Project, text: str, n: int = 200) -> Suggestions:
    """Try every draft, on its examples and on the last ``n`` commits (0: none). Saves nothing."""
    raws, guidance = read_drafts(text)
    files, tracked, checks = instruction_files(project), project.tracked_files(), existing_checks(project)
    if not files:
        raise SuggestError("This project has no instructions for agents to take rules from.")
    out: list[Suggestion] = []
    for raw in raws:
        one = _one(project, raw, files, tracked, checks)
        if not one.problem and any(s.id == one.id for s in out if not s.problem):
            one.problem = "Another draft has this id."
        out.append(one)
    offered = [s for s in out if not s.problem]
    if offered and n and project.is_git and run_git(project.root, "rev-parse", "--verify", "-q", "HEAD").strip():
        # The commits and the files are read once, for all of them. In a frozen file every line matches: nothing to count.
        past: list[PastChange] = list(past_changes(project, n))
        now = in_code_now(project, [s.chunk for s in offered if s.chunk.kind == "grep" and s.draft.pattern != FROZEN], tracked)
        for s in offered:
            try:
                s.past = replay(project, s.chunk, n, past=past, now=now.get(s.id, (0, 0)))
            except (ReplayError, RuntimeError, OSError) as error:
                s.warnings.append(f"could not be tried on past commits: {error}")
    return Suggestions(out, guidance)


test_drafts.__test__ = False  # not a test, whatever pytest makes of its name


# --- showing them ---------------------------------------------------------------------------------------


def _noisy(past: Replay) -> bool:
    return len(past.flagged) >= 3 and len(past.flagged) * 5 >= past.relevant


def _what(draft: Draft) -> str:
    where = ", ".join(draft.paths) or "any file"
    if draft.pattern == FROZEN:
        return f"Any new line in {where}"
    if draft.kind == "change":
        lines = f" on a line like {draft.pattern}" if draft.pattern else ""
        return f"A change to {where}{lines}, without one to {', '.join(draft.require)}"
    return f"New lines like {draft.pattern} in {where}"


def _past_lines(past: Replay) -> list[str]:
    commits = f"the last {past.commits} commits" if past.commits != 1 else "the only commit"
    out = [f"Would have flagged {len(past.flagged)} of {commits}; {past.relevant} touched its files."]
    for f in past.flagged[:3]:
        out.append(f"  {f.commit[:9]} {f.day} {visible(f.subject)[:70]}")
        out += [f"    {visible(h.file)}{f':{h.line}' if h.line else ''}: {visible(h.text.strip())[:110]}" for h in f.hits[:2]]
    if len(past.flagged) > 3:
        out.append(f"  and {len(past.flagged) - 3} more commits")
    if past.today:
        out.append(f"In the code now: {past.today} line{'' if past.today == 1 else 's'}. Those are left alone; only new lines are checked.")
    if _noisy(past):
        out.append("That is often. Either the check is too wide, or the project doesn't follow this rule: look before you offer it.")
    elif not past.relevant:
        out.append("No commit touched its files, so this says nothing about the check yet.")
    return out


def render(result: Suggestions, where: str) -> str:
    out = []
    offered, refused = result.offered, result.refused
    for s in offered:
        out.append(f"{visible(s.id)}: \"{visible(s.draft.description)}\" ({visible(s.source)})")
        out.append(f"  Flags: {visible(_what(s.draft))}")
        if s.past:
            out += [f"  {line}" for line in _past_lines(s.past)]
        out += [f"  Warning: {visible(w)}" for w in s.warnings]
        out.append("")
    if refused:
        out.append("Refused; correct or drop:")
        out += [f"  {visible(s.id)}: {visible(s.problem)}" for s in refused]
        out.append("")
    if result.guidance:
        n = len(result.guidance)
        out.append(f"{n} rule{' stays' if n == 1 else 's stay'} guidance: agents are told, nothing is checked.")
        out.append("")
    good = f"{len(offered)} check{'' if len(offered) == 1 else 's'} ready to offer" if offered else "No check to offer"
    out.append(f"{good}. Nothing was saved.")
    if offered:
        out.append(f"Ask the person which to add, then: tiffinai suggest --drafts {where} --add {offered[0].id}")
    return "\n".join(out)


def add(project: Project, text: str, ids: list[str]) -> list[Path]:
    """Save the drafts the person picked, on trial: all of them, or none if one can't be saved."""
    result = test_drafts(project, text, n=0)
    wanted = list(dict.fromkeys(ids))
    good = {s.id: s for s in result.offered}
    for name in wanted:
        if name not in good:
            refused = next((s for s in result.refused if s.id == name), None)
            raise SuggestError(f"{name} can't be added: {refused.problem}" if refused else f"There is no draft called {name!r}.")
    saved: list[Path] = []
    try:
        for name in wanted:
            saved.append(save(project, good[name].draft))
    except (DraftError, OSError) as error:
        for path in saved:
            path.unlink(missing_ok=True)
        raise SuggestError(f"Nothing was added: {error}") from None
    return saved
