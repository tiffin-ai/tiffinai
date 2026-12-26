"""Rules tried out without touching a project: the templates, examples to start from, and `playground/test`.

Nothing is approximated. A test writes the rule and the files to a throwaway git project, commits what was there before,
makes the change, and asks the same checker as `tiffinai check`. It takes no file of yours, no setting and no git hook, and
it runs no commands. A pattern can take practically for ever on the wrong text, and Python can't stop one, so all of it
happens in a process of its own, which is ended when the rule has run for ``SECONDS``. The folder is removed after every
test; if this process itself is ended in the middle of one, the next test does it.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path, PurePosixPath

from .approval import visible
from .authoring import Draft, DraftError, literal_of
from .chunk import Chunk
from .project import CACHE_DIR, CONTEXT_DIR, Project
from .templates import TEMPLATES, Template, find
from .text import any_glob

SECONDS = 10  # for the rule
START_SECONDS = 10  # for Python and Git to get ready first: a slow computer is not the pattern's fault
MAX_FILES, MAX_CHARACTERS, MAX_PATH = 20, 200_000, 200
FOLDER, LEFT_BEHIND = "tiffinai-playground-", 600  # seconds after which such a folder can only be a leftover
MATCHES_SHOWN, TEXT_SHOWN = 500, 200  # lines of an answer, and characters of a line
KINDS = ("", "grep", "change", "guidance")  # what can be tried; the others run a command
EVERYTHING = {"*", "**", "**/*"}


# --- templates --------------------------------------------------------------------------------------------


def _fields(template: Template) -> dict:
    """A template as the editor's form."""
    from .editor import fields_of

    draft = Draft.from_template(template)
    return fields_of(draft, literal_of(draft.pattern))


def templates_list(project: Project, params: dict) -> dict:
    """The templates of `tiffinai rule add`, and what this project has that they are about."""
    tracked, rules = project.tracked_files(), _rules_here(project)
    out = []
    for t in TEMPLATES:
        matching = sum(1 for f in tracked if any_glob(f, list(t.paths)))
        out.append({
            "id": t.id, "description": t.description, "stacks": list(t.stacks), "why": t.why, "limits": t.limits, "rule": _fields(t),
            "before": t.before, "bad": t.bad, "good": t.good, "matches": matching, "suggested": _evidence(t, matching, tracked),
            "in_project": next((c.id for c in rules if c.id == t.id or _check_of(c) == _check_of(t)), ""),
        })
    return {"templates": out}


def _rules_here(project: Project) -> list[Chunk]:
    from .compile import inspect_rules, rule_files

    return [c for c in inspect_rules(rule_files(project)).chunks if c.source.startswith(f"{CONTEXT_DIR}/")]


def _check_of(rule: Chunk | Template) -> tuple:
    """What a rule checks, to see whether two check the same."""
    if isinstance(rule, Template):
        return rule.kind, rule.pattern, sorted(rule.require), sorted(rule.paths)
    return rule.kind, str((rule.enforce or {}).get("pattern") or ""), sorted(rule.requires), sorted(rule.paths)


def _evidence(template: Template, matching: int, tracked: list[str]) -> str:
    """Why a template may suit this project: only what was counted. That files match says nothing about a framework."""
    if not matching or not template.paths or EVERYTHING.intersection(template.paths):
        return ""

    def said(n: int, globs: tuple[str, ...], here: str = "") -> str:
        return f"{n} file{'' if n == 1 else 's'}{here} match{'es' if n == 1 else ''} {', '.join(globs)}"

    text = said(matching, template.paths, " here")
    if template.require:
        also = sum(1 for f in tracked if any_glob(f, list(template.require)))
        text += f", and {said(also, template.require)}" if also else f", but none matches {', '.join(template.require)} yet"
    return text + "."


# --- examples ---------------------------------------------------------------------------------------------

NO_ANY_CAST = Template(
    id="no-any-cast",
    description="No casts to any in new TypeScript code",
    stacks=("TypeScript",),
    paths=("src/**/*.{ts,tsx}",),
    why="A cast to any turns the type checker off for that value, so a wrong field name is only found when the code runs.",
    body="Give the value its real type, or check it before you use it. Don't write `as any`.",
    kind="grep",
    pattern=r"\bas\s+any\b",
    message="Give this a real type instead of `as any`.",
    before={"src/api/orders.ts": "export async function total(id: string) {\n  const order = (await load(id)) as any;\n  return order.total;\n}\n"},
    bad={"src/api/orders.ts": "export async function total(id: string) {\n  const order = (await load(id)) as any;\n  return order.total;\n}\n\n"
         "export async function currency(id: string) {\n  const order = (await load(id)) as any;\n  return order.curency;\n}\n"},
    good={"src/api/orders.ts": "export async function total(id: string) {\n  const order = (await load(id)) as any;\n  return order.total;\n}\n\n"
          "export async function currency(id: string) {\n  const order: Order = await load(id);\n  return order.currency;\n}\n"},
    limits="It reads text, not types. `<any>order`, `order: any` and `as unknown as Order` are not found, and the words \"as any\" in a comment "
    "are. The rule no-explicit-any of typescript-eslint knows the language; use this one where it doesn't run.",
)
# Old code that breaks the rule: only the lines a change adds are checked, and the example should show that.
OLD_CODE = {"app/billing/invoices.py": "def stamp(invoice):\n    invoice.sent_at = datetime.now()  # written before the rule\n"}
EXAMPLES: tuple[tuple[str, Template, dict[str, str]], ...] = (
    ("Use clock.now(), not datetime.now()", find("use-clock"), OLD_CODE),
    ("No debugger calls left in Python code", find("no-breakpoints"), {}),
    ("No console.log in application code", find("no-console-log"), {}),
    ("No unsafe casts to any in TypeScript", NO_ANY_CAST, {}),
    ("A new model field comes with its migration", find("new-field-needs-migration"), {}),
    ("A code change comes with a changelog entry", find("changelog-entry"), {}),
)


def examples_list(project: Project, params: dict) -> dict:
    """Small changes that break a rule, each with the same change put right. Every one is run by the tests."""
    out = []
    for title, t, extra in EXAMPLES:
        before = {**extra, **t.before}
        out.append({
            "id": t.id, "title": title, "rule": _fields(t), "before": before, "after": {**before, **t.bad}, "fixed": {**before, **t.good},
            "limits": t.limits,
        })
    return {"examples": out}


# --- trying a rule ----------------------------------------------------------------------------------------


class Refused(ValueError):
    """What was asked can't be tried. ``field``: a field of the rule's form, or "files"."""

    def __init__(self, message: str, field: str = ""):
        super().__init__(message)
        self.field = field


def playground_test(project: Project, params: dict, seconds: float = SECONDS) -> dict:
    """What `tiffinai check` says about a change, with one rule, on a throwaway project. ``before`` and ``after`` hold
    whole files by path; one that is only in ``before`` is deleted by the change. Nothing of ``project`` is used.
    ``seconds``: how long the rule may take."""
    try:
        asked = _asked(params)
    except Refused as error:
        return _no(str(error), error.field)
    if not shutil.which("git"):
        return _no("The playground needs Git. Install it, then try again.")
    _clear_leftovers()
    try:
        folder = Path(tempfile.mkdtemp(prefix=FOLDER))
    except OSError as error:
        return _no(f"The playground needs a temporary folder: {error}")
    try:
        return _in_its_own_process(folder, asked, seconds)
    except OSError as error:
        return _no(f"The test could not start: {error}")
    finally:
        _clear(folder)


def _no(error: str, field: str = "") -> dict:
    return {"ok": False, "error": error, "field": field}


def _asked(params: dict) -> dict:
    """The rule and the files, once they are safe to write. The rule itself is read in the other process."""
    rule, before, after = params.get("rule"), params.get("before") or {}, params.get("after") or {}
    if not isinstance(rule, dict):
        raise Refused("Give the rule to try.")
    if str(rule.get("kind") or "") not in KINDS or rule.get("cmd") or rule.get("command"):
        raise Refused("The playground runs no commands. It can try a rule that looks for text, or one that asks for another file.", "kind")
    for files in (before, after):
        if not isinstance(files, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in files.items()):
            raise Refused("Files are given as texts by path.", "files")
    paths = [*before, *(p for p in after if p not in before)]
    if len(paths) > MAX_FILES:
        raise Refused(f"At most {MAX_FILES} files in one test.", "files")
    if sum(len(t) for files in (before, after) for t in files.values()) + len(json.dumps(rule)) > MAX_CHARACTERS:
        raise Refused(f"That is too much for one test: at most {MAX_CHARACTERS:,} characters in all.", "files")
    for path in paths:
        if problem := _path_problem(path):
            raise Refused(f"{visible(path)[:80]!r} can't be a file here: {problem}.", "files")
    if clash := _clash(before) or _clash(after) or _spelled_twice(paths):
        raise Refused(clash, "files")
    try:
        json.dumps([before, after], ensure_ascii=False).encode("utf-8")
    except UnicodeEncodeError:
        raise Refused("A file has characters that can't be saved as UTF-8.", "files") from None
    return {"rule": rule, "before": before, "after": after}


_RESERVED = re.compile(r"(?i)(con|prn|aux|nul|conin\$|conout\$|com[0-9\u00b9\u00b2\u00b3]|lpt[0-9\u00b9\u00b2\u00b3])\s*(\.|$)")
_OURS = {".git", CONTEXT_DIR, CACHE_DIR}


def _path_problem(path: str) -> str:
    """Why a path can't be written, or "". The same on every system, whatever this one allows."""
    if not path.strip():
        return "it has no name"
    if len(path) > MAX_PATH:
        return f"it is longer than {MAX_PATH} characters"
    if "\\" in path:
        return "write / between folders"
    if path.startswith("/") or re.match(r"[A-Za-z]:", path):
        return "write it from the project's top folder"
    for part in path.split("/"):
        if part in ("", ".", ".."):
            return "write it from the project's top folder, without . or .."
        if re.search(r'[<>:"|?*\x00-\x1f]', part) or visible(part) != part or part != part.strip() or part.endswith("."):
            return "it has characters that not every system allows in a name"
        if part.casefold() in _OURS:
            return "that folder belongs to Git or Tiffin AI"
        if re.search(r"~\d", part):  # git~1 is .git
            return "Windows may take that name for another file's"
        if _RESERVED.match(part):
            return "Windows keeps that name for itself"
    return ""


def _clash(files: dict[str, str]) -> str:
    folders = {str(parent) for path in files for parent in PurePosixPath(path).parents}
    both = next((path for path in files if path in folders), "")
    return f"{both!r} is both a file and a folder." if both else ""


def _spelled_twice(paths: list[str]) -> str:
    """Windows and macOS take App/x.py and app/x.py for the same file."""
    spelled: dict[str, str] = {}
    for path in paths:
        for name in (path, *(str(p) for p in PurePosixPath(path).parents)):
            if spelled.setdefault(name.casefold(), name) != name:
                return f"{spelled[name.casefold()]!r} and {name!r} differ only in capitals, and are the same on many computers."
    return ""


# It starts in an empty folder, so nothing that was typed can stand in for a module; and this package's own folder comes
# last, as that may hold other packages.
_START = "import sys; sys.path.append(sys.argv[1]); from tiffinai.playground import _child; _child()"
_CHECKING = b"checking"  # said once everything is ready, and the rule starts
_ENDED = b"Timeout ("  # what faulthandler says when it ends a process (see _child)


def _in_its_own_process(folder: Path, asked: dict, seconds: float) -> dict:
    empty = folder / "empty"
    empty.mkdir()
    command = [sys.executable, "-c", _START, str(Path(__file__).resolve().parents[1]), str(folder / "project"), str(seconds)]
    proc = subprocess.Popen(
        command, cwd=empty, env=_environment(empty), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    limit = START_SECONDS + seconds
    try:
        out, err = proc.communicate(json.dumps(asked).encode("ascii"), timeout=limit)
    except subprocess.TimeoutExpired:  # it was not ready in time, or could not end itself
        proc.kill()
        try:
            out, err = proc.communicate(timeout=3)
        except subprocess.TimeoutExpired:
            out = err = b""
        if not out.startswith(_CHECKING):
            return _no(f"The test was not ready after {limit:g} seconds, so nothing was checked. Try it again.")
        err = _ENDED
    except BaseException:
        proc.kill()
        raise
    said = out.splitlines()
    if said == [_CHECKING] and _ENDED in err:
        return _no(
            f"Stopped after {seconds:g} second{'' if seconds == 1 else 's'}: the pattern probably takes too long on this text. "
            "A repeat inside a repeat, such as (a+)+, is the usual reason.", "pattern",
        )
    try:
        answer = json.loads(said[-1])
    except (IndexError, ValueError):
        last = err.decode("utf-8", "replace").strip().splitlines()[-1:]
        return _no("The test stopped before it had an answer" + (f": {visible(last[0])[:200]}" if last else "."))
    return answer if isinstance(answer, dict) else _no("The test gave no answer.")


def _environment(empty: Path) -> dict[str, str]:
    """Git as if nobody had ever set it up: no settings, hooks or ignored files of yours, and none that an editor or
    another git command passed along."""
    kept = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_") or k.upper() == "GIT_EXEC_PATH"}
    return {
        **kept, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0", "XDG_CONFIG_HOME": str(empty),
        "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.hooksPath", "GIT_CONFIG_VALUE_0": str(empty),
    }


def _clear(folder: Path) -> None:
    """Remove it, also when a process that was just ended still holds a file for a moment."""
    from .demo import _remove

    for _ in range(30):
        try:
            _remove(folder)
            return
        except OSError:
            if not folder.exists():
                return
            time.sleep(0.1)
    shutil.rmtree(folder, ignore_errors=True)


def _clear_leftovers() -> None:
    """An editor ends its engine to stop a test, and then nothing here runs any more."""
    from .demo import _remove

    for old in Path(tempfile.gettempdir()).glob(f"{FOLDER}*"):
        try:
            if not old.is_symlink() and time.time() - old.stat().st_mtime > LEFT_BEHIND:
                _remove(old)
        except OSError:
            pass  # in use, or someone else's


# --- in the other process ---------------------------------------------------------------------------------


def _child() -> None:
    """Read the test from stdin and answer on stdout, in the folder named on the command line."""
    import faulthandler

    seconds = float(sys.argv[3])
    # The one thing in Python that can end a process while a pattern runs, and also when whoever started this is gone.
    faulthandler.dump_traceback_later(START_SECONDS + seconds, exit=True)

    def ready() -> None:
        sys.stdout.write(_CHECKING.decode() + "\n")
        sys.stdout.flush()
        faulthandler.dump_traceback_later(seconds, exit=True)

    try:
        asked = json.loads(sys.stdin.buffer.read())
        answer = _try(Path(sys.argv[2]), asked["rule"], asked["before"], asked["after"], ready)
    except DraftError as error:
        answer = _no(str(error), error.field)
    except Exception as error:  # noqa: BLE001 - an answer is worth more than a traceback
        answer = _no(f"The test could not run: {error or type(error).__name__}")
    sys.stdout.write(json.dumps(answer) + "\n")
    sys.stdout.flush()


def _try(root: Path, fields: dict, before: dict[str, str], after: dict[str, str], ready: Callable[[], None]) -> dict:
    from .authoring import validate
    from .contribution import make_plan, outcome, run_plan, summary, to_dict
    from .demo import _git, _write
    from .editor import draft_of

    draft = draft_of(fields)
    if _RESERVED.match(draft.id):
        raise DraftError(f"{draft.id!r} can't be a file's name on Windows. Choose another id.", "id")
    root.mkdir()
    project = Project(root.resolve())
    _git(root, "init", "-q", "--template=")
    checked = validate(project, draft, sorted({*before, *after}))
    _write(root, {**before, draft.rel: draft.text()})
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "--allow-empty", "-m", "Before the change")
    for path in before:
        if path not in after:
            _delete(root, path)
    _write(root, after)

    plan = make_plan(project, base="HEAD")
    ready()
    report = run_plan(plan, lambda _rule: False)
    rule = next(c for c in plan.chunks if c.id == draft.id)
    matches = _matches(project, rule, plan.changes, before, after)
    warnings = list(checked.warnings)
    if len(matches) > MATCHES_SHOWN:
        warnings.append(f"The pattern matches {len(matches):,} lines. Only the first {MATCHES_SHOWN} are listed.")
    return {
        "ok": True, "outcome": outcome(report), "would_block": report.failed, "summary": summary(report),
        "violations": to_dict(report)["violations"],
        "new_lines": {c.path: sorted(c.lines) for c in plan.changes if c.path},
        "matches": matches[:MATCHES_SHOWN], "warnings": warnings,
    }


def _delete(root: Path, path: str) -> None:
    """A file, and the folders that are empty without it: one of them may be a file after the change."""
    target = root / path
    target.unlink()
    for parent in target.parents:
        if parent == root or any(parent.iterdir()):
            return
        parent.rmdir()


def _matches(project: Project, rule: Chunk, changes: list, before: dict[str, str], after: dict[str, str]) -> list[dict]:
    """Every line after the change that has the rule's pattern, and what became of it. `checks.new_hits` decides; the rest
    only finds the words for it."""
    from .changes import FileChange, whole_file
    from .checks import new_hits, satisfied, seen_by, targets

    source = (rule.enforce or {}).get("pattern")
    if not source:
        return []
    pattern = _Once(str(source))
    seen = seen_by(rule, changes)
    hits = {(change.path, n) for change, n, _ in new_hits(pattern, seen)}
    edited, new = _edited(pattern, seen), {c.path: c.lines for c in changes if c.path}
    wanted = ", ".join(rule.requires)
    came_along = rule.kind == "change" and satisfied(rule, changes)

    def verdict(path: str, n: int) -> tuple[bool, str]:
        if (path, n) in hits:
            if came_along:
                return False, f"a change to {wanted} goes with it"
            if n not in new.get(path, ()):
                return True, "the file moved to where the rule applies, so all of it counts as new"
            return True, f"a new line, without a change to {wanted}" if rule.kind == "change" else "a new line"
        if not targets(rule, [FileChange(path)]):
            return False, "the file is not one the rule is about"
        if path not in new and path not in before:
            return False, "Git ignores the file"
        if n not in new.get(path, ()):
            return False, "was there before"
        return False, "was there before the line was edited" if (path, n) in edited else "moved, not new"

    out = []
    for path in sorted(after):
        whole = whole_file(project, path)
        for n, line in whole.added() if whole else ():
            if pattern.search(line):
                flagged, reason = verdict(path, n)
                text = line if len(line) <= TEXT_SHOWN else line[: TEXT_SHOWN - 3] + "..."
                out.append({"file": path, "line": n, "text": text, "flagged": flagged, "reason": reason})
    return out


class _Once:
    """A pattern that looks at each line once, however often it is asked: a slow one must not get slower here."""

    def __init__(self, source: str):
        self.search = lru_cache(maxsize=None)(re.compile(source).search)


def _edited(pattern: _Once, seen: list) -> set[tuple[str, int]]:
    """The lines that had the same match before they were edited, paired as `checks.new_hits` does."""
    out = set()
    for change in seen:
        for hunk in change.hunks:
            old = [m[0] for line in hunk.removed if (m := pattern.search(line))]
            for n, line in enumerate(hunk.added, hunk.start):
                if old and (m := pattern.search(line)) and m[0] in old:
                    old.remove(m[0])
                    out.add((change.path, n))
    return out
