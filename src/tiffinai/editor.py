"""Rules and checks for an editor: what `tiffinai labs engine` answers about them.

Thin on purpose. Rules are written by `authoring`, checked by `contribution`, replayed by `replay` and read by
`compile`, as on the command line; this only turns their answers into what the protocol in docs/engine.md says.
A rule travels as a flat form (``fields_of`` and ``draft_of``), so the editor never has to know the file format.

Only ``rules_save`` writes, and only a new file. Nothing here approves a command: that is for a person in a terminal.
What a client asks for that makes no sense, such as a path outside the project, is a ValueError.
"""

from __future__ import annotations

import posixpath
import re
from datetime import date

import yaml

from .approval import Approvals, named_files, visible
from .authoring import ID, Draft, DraftError, check_pattern, clean_paths, literal_of, literal_pattern, save, suggest_id, validate
from .changes import BaseError, whole_file
from .checks import LINE_BREAK, is_about, targets
from .chunk import MODES, Chunk, parse_text, split_frontmatter
from .compile import _linked, inspect_rules, review_date, rule_files
from .contribution import HERE, CheckError, Report, make_plan, permission, run_plan, to_dict
from .project import CONTEXT_DIR, CORE_FILE, Project, git_bytes, run_git
from .replay import ReplayError, replay
from .text import any_glob, glob_match

CORE = f"{CONTEXT_DIR}/{CORE_FILE}"
FORM = ("id", "description", "paths", "why", "owner", "review_by", "enforce")  # what a form can hold of a rule file
FORM_CHECK = {"grep": ("kind", "pattern", "message", "fix", "mode"), "change": ("kind", "pattern", "require", "message", "mode")}
MAX_COMMITS = 1000
EXAMPLES = 5  # files shown for a rule's paths
BROAD, MANY = 0.5, 40  # more than half of a project with this many files is worth a second look


# --- a rule as a form --------------------------------------------------------------------------------------


def draft_of(params: dict) -> Draft:
    """A rule from an editor's form, by the code `tiffinai rule add` uses: a literal is escaped and matched as a whole
    name, a pattern is checked, and a check starts on trial unless ``trial`` is false. Raises DraftError."""

    def text(key: str) -> str:
        return str(params.get(key) or "").strip()

    def globs(key: str) -> list[str]:
        given = params.get(key) or []
        return clean_paths([given] if isinstance(given, str) else [str(x) for x in given], key)

    literal, pattern, message, why = text("literal"), str(params.get("pattern") or ""), text("message"), text("why")
    wanted = text("kind")
    if wanted not in ("", "grep", "change", "guidance"):
        raise DraftError(f"{visible(wanted)!r} rules are written by hand, not in a form: a person has to read the command they run.", "kind")
    if wanted == "guidance":
        literal = pattern = ""
    if literal:
        found = literal_pattern(literal)
        if pattern and pattern != found:
            raise DraftError("Give the text to look for or a pattern, not both.", "pattern")
        pattern = found
    if pattern:
        pattern = check_pattern(pattern)
    require = globs("require") if wanted in ("", "change") else []
    # Before 0.15 a client sent no kind: a pattern made it a check, and nothing else did.
    kind = "" if wanted == "guidance" else wanted or ("change" if require else "grep" if pattern else "")
    return Draft(
        id=text("id") or suggest_id(literal or pattern, text("instead")),
        description=(text("description") or message or why)[:200], why=why, body=text("text") or message or why,
        paths=globs("paths"), kind=kind, pattern=pattern, require=require,
        message=message if kind else "", trial=bool(kind) and params.get("trial", True) is not False,
        owner=text("owner"), review_by=text("review_by"),
        fix_find=str(params.get("fix_find") or ""), fix_replace=str(params.get("fix_replace") or ""),  # spaces count here
    )


def fields_of(draft: Draft, literal: str = "") -> dict:
    """The same rule as a form. ``literal``: the text its pattern was made from, when that is known."""
    return {
        "id": draft.id, "description": draft.description, "why": draft.why, "text": draft.body, "paths": list(draft.paths),
        "kind": draft.kind or "guidance", "literal": literal, "pattern": draft.pattern, "require": list(draft.require),
        "message": draft.message, "trial": draft.trial or not draft.kind,  # guidance that gets a check starts on trial
        "owner": draft.owner, "review_by": draft.review_by, "fix_find": draft.fix_find, "fix_replace": draft.fix_replace,
    }


def _refused(error: Exception) -> dict:
    return {"ok": False, "error": str(error), "field": getattr(error, "field", "")}


# --- reading rules -----------------------------------------------------------------------------------------


def _given(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _allowed(approvals: Approvals, chunk: Chunk) -> bool:
    try:
        return approvals.allows(chunk)
    except OSError:  # a file the command names can't be read, so nobody can tell that it is the same
        return False


def rules_list(project: Project, params: dict) -> dict:
    """The rules in .context/, and the files that can't be read as one."""
    result = inspect_rules(rule_files(project))
    approvals, today = Approvals(project), date.today()
    rules = []
    for c in result.chunks:
        enforce, due = c.enforce or {}, review_date(c.review_by)
        rules.append({
            "id": c.id, "source": c.source, "kind": c.kind or "guidance",
            "mode": None if not c.enforced else "trial" if c.trial else "block", "paths": c.paths,
            "owner": _given(c.owner), "review_by": _given(c.review_by), "overdue": bool(due and due < today),
            "why": c.why, "description": c.description, "priority": c.priority,
            "message": str(enforce.get("message") or ""), "pattern": str(enforce.get("pattern") or ""), "require": c.requires,
            "command": visible(c.command), "allowed": _allowed(approvals, c) if c.command else None,
        })
    return {"rules": rules, "broken": result.rejected}


def _read_rule(project: Project, source: object) -> tuple[str, str]:
    """A rule file's path from the project's root, and its text. Only a file in .context/, and never through a link."""
    asked = str(source or "")
    rel = posixpath.normpath(project.rel(asked.replace("\\", "/")))
    if not rel.startswith(f"{CONTEXT_DIR}/") or not rel.endswith(".md"):
        raise DraftError(f"{visible(asked)!r} is not a rule file of this project. Rules are the .md files in {CONTEXT_DIR}/.")
    if rel == CORE:
        raise DraftError(f"{CORE} is not a rule: agents are sent it as it is. Open it in the editor.")
    path = project.root
    try:
        for part in rel.split("/"):
            path /= part
            if _linked(path.lstat()):
                raise DraftError(f"{rel} is a link, or in a linked folder. Rules are not read through links.")
        return rel, path.read_bytes().decode("utf-8-sig")
    except FileNotFoundError:
        raise DraftError(f"There is no file {rel}.") from None
    except UnicodeDecodeError:
        raise DraftError(f"{rel} is not UTF-8, so it can't be read as a rule.") from None
    except OSError as error:
        raise DraftError(f"{rel} can't be read: {error.strerror or error}.") from None


def _settings(text: str) -> str:
    """The YAML between the two lines of ---, as ``split_frontmatter`` reads it, or "" when there is none."""
    lines = text.splitlines()
    if not text.startswith("---"):
        return ""
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), 1)
    return "\n".join(lines[1:end])


def _named(names: list[str]) -> str:
    said = [f"`{visible(n)}`" for n in names]
    return said[0] if len(said) == 1 else f"{', '.join(said[:-1])} and {said[-1]}"


def _yaml_a_form_loses(head: str) -> str:
    """Why these settings can't be written again from their values alone, or "". In doubt, it says they can't."""
    covered: list[tuple[int, int]] = []  # where a # is text, not the start of a comment
    for token in yaml.scan(head, Loader=yaml.SafeLoader):
        if isinstance(token, (yaml.AnchorToken, yaml.AliasToken, yaml.TagToken, yaml.DirectiveToken)):
            return "The form can't keep the YAML anchors or tags in its settings."
        if isinstance(token, yaml.ScalarToken):
            start = token.start_mark.index
            if token.style in ("|", ">"):  # a comment can follow the sign that starts a block of text
                start = head.find("\n", start)
            covered.append((start, token.end_mark.index))
    for at in (m.start() for m in re.finditer("#", head)):
        if not any(start <= at < end for start, end in covered):
            comment = visible(head[at:].split("\n", 1)[0].strip())
            return f"The form can't keep the comments in its settings, such as `{comment if len(comment) <= 60 else comment[:57] + '...'}`."
    top = yaml.compose(head, Loader=yaml.SafeLoader)
    for node in [top, *(value for _, value in top.value)] if isinstance(top, yaml.MappingNode) else []:
        keys = [str(key.value) for key, _ in node.value] if isinstance(node, yaml.MappingNode) else []
        if twice := [k for k in dict.fromkeys(keys) if keys.count(k) > 1]:
            return f"Its settings have {_named(twice)} twice, and the form can keep only one."
    return ""


def _as_form(rel: str, text: str) -> tuple[dict | None, str]:
    """A rule file as a form, and in one sentence what the form can't keep of it: "" when nothing would be lost. No
    form at all for what it can't show, such as a rule that runs a command."""
    text = text.replace("\r\n", "\n")
    try:
        meta, _ = split_frontmatter(text)
        chunk = parse_text(text, rel)
    except (ValueError, TypeError, AttributeError, RecursionError, yaml.YAMLError):
        return None, "Its settings can't be read, so correct the file first."
    if chunk.command or chunk.kind in ("lint", "script"):
        return None, "It runs a command. Such a rule is written by hand, so that a person reads the command."
    if chunk.enforce is not None and chunk.kind not in FORM_CHECK:
        return None, "Its `enforce` is not a check the form knows."
    enforce = chunk.enforce or {}
    fix = enforce.get("fix")
    fix = fix if isinstance(fix, dict) and all(isinstance(fix.get(k), str) for k in ("find", "replace")) else {}
    draft = Draft(
        id=chunk.id, description=chunk.description, why=chunk.why, body=chunk.body, paths=chunk.paths, kind=chunk.kind,
        pattern=str(enforce.get("pattern") or ""), require=chunk.requires, message=str(enforce.get("message") or ""), trial=chunk.trial,
        owner=_given(chunk.owner) or "", review_by=_given(chunk.review_by) or "",
        fix_find=fix.get("find", ""), fix_replace=fix.get("replace", ""),
    )
    fields = fields_of(draft, literal_of(draft.pattern))
    if extra := [str(k) for k in meta if k not in FORM] + [f"enforce.{k}" for k in enforce if k not in FORM_CHECK[chunk.kind]]:
        return fields, f"The form has no place for {_named(extra)}."
    if set(fix) - {"find", "replace"} or ("fix" in enforce and not fix):
        return fields, "The form can't keep its `enforce.fix` as it is written."
    if lost := _yaml_a_form_loses(_settings(text)):
        return fields, lost
    if LINE_BREAK.search(text.replace("\n", "")):
        return fields, "The form can't keep the unusual line breaks in it."
    if not ID.fullmatch(chunk.id):
        return fields, f"The form can't keep its id `{visible(chunk.id)}`: ids there are lowercase letters, digits and dashes."
    try:
        again = parse_text(draft_of(fields).text(), rel)
    except (ValueError, yaml.YAMLError) as error:
        return fields, str(error)
    after = again.enforce or {}
    # What is empty may be filled in. What says something has to come out as it was; `mode: block` is what no mode means.
    for name, was, now in (
        ("description", chunk.description.strip(), again.description), ("why", chunk.why.strip(), again.why), ("paths", chunk.paths, again.paths),
        ("owner", chunk.owner, again.owner), ("review_by", chunk.review_by, again.review_by),
        ("enforce.pattern", draft.pattern, str(after.get("pattern") or "")), ("enforce.require", chunk.requires, again.requires),
        ("enforce.message", draft.message.strip(), str(after.get("message") or "")), ("enforce.mode", chunk.trial, again.trial),
        ("enforce.fix", fix, after.get("fix")),
    ):
        if was and was != now:
            return fields, f"The form can't keep its {_named([name])} as it is written."
    if chunk.body.rstrip() != again.body.rstrip():
        return fields, "The form can't keep the text below its settings as it is written."
    return fields, ""


def rules_read(project: Project, params: dict) -> dict:
    """One rule file for the form, and whether the form can change it without losing any of it."""
    try:
        source, text = _read_rule(project, params["source"])
    except DraftError as error:
        return _refused(error)
    fields, reason = _as_form(source, text)
    if not reason and posixpath.basename(source).startswith("_"):
        reason = "It is a draft: files whose names start with _ are not loaded. Rename it first."
    return {"ok": True, "source": source, "text": text, "editable": not reason, "reason": reason, "fields": fields}


def _inside(project: Project, path: object) -> str:
    """A path from the project's root, with /. Refuses one outside of it, also through a link."""
    asked = str(path)
    if not asked.strip():
        raise ValueError("Name a file of the project.")
    root = project.root.resolve()
    full = (root / asked).resolve()  # an absolute path stays what it is
    if not full.is_relative_to(root):
        raise ValueError(f"{visible(asked)} is outside the project {project.root}.")
    return full.relative_to(root).as_posix()


def rules_for_file(project: Project, params: dict) -> dict:
    """Which rules are about a file, and why or why not. By the test the checks use."""
    rel = _inside(project, params["path"])
    now = whole_file(project, rel)
    rules = []
    for c in inspect_rules(rule_files(project)).chunks:
        applies = bool(targets(c, [now])) if now else is_about(c, rel)
        if c.paths:
            why = next((f"matches {p}" for p in c.paths if glob_match(rel, p)), "its paths don't match this file")
            if not applies and c.kind == "change" and any_glob(rel, c.requires):
                why += ", but this is a file it asks for when others change"
        elif applies and not c.enforced and c.scope != "global":
            why = "names no files, so agents get it with prompts about its subject"
        elif applies:
            why = "is about every file"
        elif is_about(c, rel):
            why = "is about every text file, and this one is not text"
        else:
            why = "is about every file except the rules themselves"
        rules.append({"id": c.id, "applies": applies, "why": why})
    return {"path": rel, "rules": rules}


# --- writing rules -----------------------------------------------------------------------------------------


def _checked(project: Project, params: dict) -> tuple[Draft, dict]:
    """A draft, and what is worth knowing before it is saved: the file, warnings and what it is about. Raises DraftError."""
    replaces = ""
    if params.get("replaces"):
        replaces, text = _read_rule(project, params["replaces"])
        if lost := _as_form(replaces, text)[1]:  # the file may not be what the form was filled from
            raise DraftError(f"{replaces} can't be changed in a form. {lost}")
    draft = draft_of(params)
    tracked = project.tracked_files()
    checked = validate(project, draft, tracked, replaces)
    matched = [f for f in tracked if any_glob(f, draft.paths)] if draft.paths else tracked
    warnings = list(checked.warnings)
    if draft.kind and not draft.paths:
        warnings.append("it names no paths, so it is about every file")
    elif draft.paths and matched and len(matched) == len(tracked):
        warnings.append(f"its paths match every file of the project ({len(tracked)})")
    elif draft.paths and len(tracked) >= MANY and len(matched) > len(tracked) * BROAD:
        warnings.append(f"its paths match {len(matched)} of the project's {len(tracked)} files")
    if draft.fix_find and not draft.fix_replace:
        warnings.append("its fix takes the text out and puts nothing in its place")
    return draft, {
        "ok": True, "id": draft.id, "path": replaces or draft.rel, "text": draft.text(), "warnings": warnings, "pattern": draft.pattern,
        "files": {"matched": len(matched), "of": len(tracked), "examples": matched[:EXAMPLES]},
    }


def rules_draft(project: Project, params: dict) -> dict:
    """The rule file a form would give, checked as `tiffinai build` would. Writes nothing. With ``replaces``, the new
    text of that rule's file: writing it is the editor's, so that it can be undone there."""
    try:
        return _checked(project, params)[1]
    except DraftError as error:
        return _refused(error)


def rules_save(project: Project, params: dict) -> dict:
    """Write a new rule; never over a file that exists."""
    if params.get("replaces"):
        return _refused(DraftError("Only new rules are saved here. Ask rules/draft for the new text, and change the file in the editor."))
    try:
        path = save(project, _checked(project, params)[0])
    except DraftError as error:
        return _refused(error)
    except OSError as error:
        return _refused(DraftError(f"The rule could not be written: {error.strerror or error}."))
    return {"ok": True, "path": project.rel(path)}


def _with_mode(text: str, mode: str) -> str:
    """The rule file with another ``enforce.mode``, put where YAML says it is, so that all else stays as it was."""
    lines = text.splitlines(keepends=True)
    top = yaml.compose(_settings(text), Loader=yaml.SafeLoader)
    enforce = next(value for key, value in reversed(top.value) if key.value == "enforce")
    keys = {key.value: (key, value) for key, value in enforce.value}

    def written(word: str, like: yaml.ScalarNode) -> str:
        return f"{like.style}{word}{like.style}" if like.style in ("'", '"') else word

    if "mode" in keys:
        _, value = keys["mode"]
        n, start, end = value.start_mark.line + 1, value.start_mark.column, value.end_mark.column  # + 1: the first ---
        lines[n] = lines[n][:start] + written(mode, value) + lines[n][end:]
        return "".join(lines)
    key, value = keys["kind"]
    added = f"{written('mode', key)}: {written(mode, value)}"
    if enforce.flow_style:
        last = enforce.value[-1][1].end_mark
        n = last.line + 1
        lines[n] = f"{lines[n][: last.column]}, {added}{lines[n][last.column :]}"
    else:
        n = value.end_mark.line + 1
        ending = lines[n][len(lines[n].splitlines()[0]) :]
        lines.insert(n + 1, " " * key.start_mark.column + added + ending)
    return "".join(lines)


def rules_mode(project: Project, params: dict) -> dict:
    """A rule file's text with only its mode changed: "block" or "trial". Writes nothing."""
    mode = params["mode"]
    try:
        if mode not in MODES:
            raise DraftError(f"The mode of a rule is {' or '.join(MODES)}.")
        source, text = _read_rule(project, params["source"])
        by_hand = DraftError(f"The mode of {source} can't be changed safely here. Open the file and set `mode: {mode}` under `enforce` by hand.")
        try:
            meta, body = split_frontmatter(text)
            chunk = parse_text(text, source)
        except (ValueError, TypeError, yaml.YAMLError):
            raise DraftError(f"The settings of {source} can't be read. Correct the file first.") from None
        if not chunk.enforced:
            raise DraftError(f"{source} has no check, so it neither blocks nor is on trial.")
        if chunk.enforce.get("mode", "block") == mode:
            return {"ok": True, "before": text, "text": text}
        try:
            new = _with_mode(text, mode)
            same = split_frontmatter(new) == ({**meta, "enforce": {**meta["enforce"], "mode": mode}}, body)
        except (ValueError, KeyError, IndexError, AttributeError, TypeError, StopIteration, yaml.YAMLError):
            raise by_hand from None
        if not same:
            raise by_hand
    except DraftError as error:
        return {"ok": False, "error": str(error)}
    return {"ok": True, "before": text, "text": new}


def rules_replay(project: Project, params: dict) -> dict:
    """What a rule would have said about past commits: a rule of the project (``id``), or one still in the form (``rule``)."""
    from .panels import replay_json

    n = min(max(int(params.get("n") or 200), 1), MAX_COMMITS)
    try:
        chunk = _rule_to_replay(project, params)
        if not project.is_git:
            raise ReplayError("This folder is not a git repository, so there are no past commits to try the rule on.")
        if not run_git(project.root, "rev-parse", "--verify", "--quiet", "HEAD").strip():
            raise ReplayError("This repository has no commits yet, so there is nothing to try the rule on.")
        past = replay(project, chunk, n)
    except (ReplayError, DraftError, RuntimeError, OSError) as error:
        return {"ok": False, "error": str(error)}
    answer = replay_json(past)
    if past.flagged:
        what = "commits" if past.whole else "lines"
        answer["notes"] = [f"These are {what} that match, not proven mistakes. Read them before the rule may block.", *answer["notes"]]
    if past.commits < n:
        there = "is only 1 commit" if past.commits == 1 else f"are only {past.commits} commits"
        answer["notes"] = [*answer["notes"], f"There {there} here, leaving out merges."]
    return {"ok": True, **answer}


def _rule_to_replay(project: Project, params: dict) -> Chunk:
    if isinstance(form := params.get("rule"), dict):
        draft = draft_of(form)
        return parse_text(draft.text(), draft.rel)
    name = str(params["id"])
    result = inspect_rules(rule_files(project))
    if chunk := next((c for c in result.chunks if c.id == name), None):
        return chunk
    for source, reason in result.rejected.items():
        if posixpath.basename(source) == f"{name}.md":
            raise ReplayError(f"{source} can't be used: {reason}.")
    raise ReplayError(f"There is no rule called {visible(name)!r} in {CONTEXT_DIR}/.")


# --- checking ----------------------------------------------------------------------------------------------


def _not_checked(reason: str, files: list[str] | None = None) -> dict:
    """The answer when there is nothing to say about the files: the shape of any other check, and never a pass."""
    return {
        "failed": False, "outcome": "not_checked", "complete": False, "summary": f"Nothing was checked: {reason.rstrip('.')}.",
        "nothing_checked": reason, "note": reason, "base": None, "rules_from": "", "files": files or [], "rules": [], "violations": [],
        "on_unchanged_lines": [], "not_checked": [], "unchecked": [], "notes": [], "untracked": [],
    }


def _why_not(project: Project, error: Exception) -> str:
    if isinstance(error, CheckError) and not project.is_git:
        return "this folder is not a git repository, so there is nothing to compare with"
    return str(error)


def _unknown_to_git(project: Project, files: list[str]) -> dict[str, str]:
    """Of the files and folders someone named, those that git says nothing about, and why: git ignores them, or there
    is no such file. "Nothing changed" would be a wrong answer for them."""
    only = files if len(files) == 1 else []  # git stops at a name inside a submodule, so many are looked up in the whole list
    listed = git_bytes(project.root, "--literal-pathspecs", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *only)
    known = set(listed.decode("utf-8", "replace").split("\0")) - {""}
    out = {}
    for name in files:
        if name in known or name == "." or any(k.startswith(f"{name}/") for k in known):
            continue
        out[name] = (
            f"git leaves {visible(name)} out (it is ignored, or belongs to another repository), so nobody can tell which of its lines are new"
            if (project.root / name).exists() else f"there is no file {visible(name)}"
        )
    return out


def _told(project: Project, report: Report, named: list[str]) -> dict:
    """A report as the editor is sent it. It says two things more than the command line does: which of the ``named``
    files git doesn't know, and that a command you did allow was not run because this check runs none."""
    data = to_dict(report)
    waiting = {c.id: c for c in report.result.waiting}
    approvals = Approvals(project)
    held = [u for u in data["unchecked"] if u["reason"] == "approval" and _allowed(approvals, waiting[u["rule_id"]])]
    for u in held:
        u["reason"], u["detail"] = "did_not_finish", f"This check runs no commands, so this one was not run: {u['detail']}"
    if held and data["outcome"] == "approval_needed":
        data["outcome"] = "not_checked"
        data["nothing_checked"] = "every rule about these files runs a command, and this check runs none"
        data["summary"] = f"Nothing was checked: {data['nothing_checked']}."
    named = [f for f in named if f not in data["files"]]
    if named and not report.plan.whole and data["outcome"] in ("no_changes", "not_applicable", "passed", "partial"):
        if unknown := _unknown_to_git(project, named):
            data["complete"] = False
            if data["outcome"] == "no_changes":
                return {**_not_checked("; ".join(unknown.values())), "base": data["base"], "rules_from": data["rules_from"], "notes": data["notes"]}
            data["outcome"] = {"passed": "partial", "not_applicable": "not_checked"}.get(data["outcome"], data["outcome"])
            data["notes"] = [*data["notes"], *(f"Not checked: {why}." for why in unknown.values())]
    return data


def check_file(project: Project, params: dict) -> dict:
    """What the rules find in the new lines of one file, as `tiffinai check <file>` does. No command runs."""
    rel = _inside(project, params["path"])
    if (project.root / rel).is_dir():
        return _not_checked(f"{visible(rel)} is a folder")
    try:
        report = run_plan(make_plan(project, [rel]), lambda _rule: False)
    except (CheckError, BaseError, RuntimeError, OSError) as error:
        return _not_checked(_why_not(project, error))
    return _told(project, report, [rel])


def check_changes(project: Project, params: dict) -> dict:
    """What the rules find in the contribution, or in some files of it, as `tiffinai check` does. Commands run only when
    ``runCommands`` is true, and then only those you allowed in a terminal with `tiffinai approve`."""
    given = params.get("paths")
    if given is not None and not isinstance(given, list):
        raise ValueError("paths is a list of files and folders.")
    paths = list(dict.fromkeys(_inside(project, p) for p in given or []))
    if given is not None and not paths:
        return _not_checked("no files were named")
    run = params.get("runCommands") is True
    try:
        plan = make_plan(project, paths or None, params.get("whole") is True, _given(params.get("base")), _given(params.get("rulesFrom")) or HERE)
        report = run_plan(plan, permission(plan, False) if run else lambda _rule: False)
    except (CheckError, BaseError, RuntimeError, OSError) as error:
        return _not_checked(_why_not(project, error))
    data = _told(project, report, paths)
    new = set(git_bytes(project.root, "ls-files", "-z", "--others", "--exclude-standard").decode("utf-8", "replace").split("\0"))
    data["untracked"] = [f for f in data["files"] if f in new]
    return data


def approvals_list(project: Project, params: dict) -> dict:
    """Every rule that runs a command, and whether you allowed it on this computer."""
    approvals = Approvals(project)

    def state(chunk: Chunk) -> str:
        if _allowed(approvals, chunk):
            return "allowed"
        try:
            return "changed" if approvals.changed(chunk) else "waiting"
        except OSError:
            return "waiting"

    return {"commands": [
        {
            "id": c.id, "description": visible(c.description), "command": visible(c.command),
            "files": [visible(f) for f in named_files(project, c)], "state": state(c),
        }
        for c in inspect_rules(rule_files(project)).chunks if c.command
    ]}
