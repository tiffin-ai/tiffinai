"""The engine's answers about rules and checks, for an editor: never a pass that isn't one, nothing written that was
not asked for, no command run that nobody allowed."""

import json
import os
import shutil
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

from tiffinai import editor
from tiffinai.approval import Approvals
from tiffinai.authoring import Draft, DraftError, clean_paths, literal_of, literal_pattern, validate
from tiffinai.changes import FileChange, Hunk
from tiffinai.checks import check
from tiffinai.chunk import parse_text, split_frontmatter
from tiffinai.compile import inspect_rules, rule_files
from tiffinai.contribution import make_plan, run_plan, to_json, to_markdown, to_text
from tiffinai.engine import ELSEWHERE
from tiffinai.project import Project, run_git

from .conftest import commit, git, write
from .test_engine import Client

PYTHON = f'"{sys.executable}"'
CLOCK = {
    "id": "use-clock", "description": "Use the clock", "why": "Tests freeze the clock.", "text": "Call clock.now().",
    "paths": ["app/**/*.py"], "kind": "grep", "literal": "datetime.now()", "message": "Use clock.now().", "trial": True,
}


def rule(name: str, enforce: str = "", paths: str = "['app/**/*.py']", extra: str = "") -> str:
    check = f"enforce: {enforce}\n" if enforce else ""
    where = f"paths: {paths}\n" if paths else ""
    return f"---\nid: {name}\n{where}why: Because of {name}.\n{extra}{check}---\nText of {name}.\n"


GREP = rule("no-print", "{kind: grep, pattern: 'print\\(', message: Use the logger}")
TRIAL = rule("no-todo", "{kind: grep, pattern: 'TODO', message: Track it, mode: trial}")
CHANGE = rule("needs-docs", "{kind: change, require: ['docs/**'], message: Update the docs}")


@pytest.fixture(autouse=True)
def not_in_ci(monkeypatch):
    for name in ("CI", "GITHUB_ACTIONS", "GITHUB_EVENT_NAME"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def folder(tmp_path: Path) -> Project:
    """A project without git, for what only reads and writes rule files."""
    root = tmp_path / "app"
    (root / ".context/rules").mkdir(parents=True)
    return Project(root.resolve())


@pytest.fixture
def small(tmp_path: Path) -> Project:
    """One commit: two source files, a guide, and no rules."""
    root = tmp_path / "app"
    root.mkdir()
    git(root, "init", "-q")
    commit(root, "Start", {
        "app/orders.py": "def total(order):\n    return 0\n", "app/util.py": "X = 1\n", "docs/guide.md": "Guide\n", ".gitignore": "secret/\n",
    }, 1_700_000_000)
    return Project(root.resolve())


def rules(project: Project, *texts: str) -> None:
    """Rule files, by their ids, committed so that they are no part of the change."""
    commit(project.root, "Rules", {f".context/rules/{parse_text(t, 'x.md').id}.md": t for t in texts}, 1_700_100_000)


def command_rule(cmd: str, name: str = "lint", paths: str = "['app/**/*.py']") -> str:
    return rule(name, json.dumps({"kind": "lint", "cmd": cmd, "message": "Lint failed"}), paths)


def everything(project: Project) -> dict[str, bytes]:
    """Every file there is, but for git's own and the local cache."""
    return {
        p.relative_to(project.root).as_posix(): p.read_bytes() for p in project.root.rglob("*")
        if p.is_file() and not {".git", ".tiffinai"} & set(p.relative_to(project.root).parts)
    }


def source_of(name: str) -> str:
    return f".context/rules/{name}.md"


# --- the list ---


def test_the_list_keeps_what_older_clients_read_and_says_more(small):
    long_ago, later = (date.today() - timedelta(days=2)).isoformat(), (date.today() + timedelta(days=2)).isoformat()
    write(small.root, source_of("no-print"), GREP.replace("why:", f"owner: '@ana'\nreview_by: {long_ago}\ndescription: No print\nwhy:"))
    write(small.root, source_of("needs-docs"), CHANGE.replace("why:", f"review_by: {later}\nwhy:"))
    write(small.root, source_of("lint"), command_rule("python lint.py {files}"))
    write(small.root, source_of("style"), rule("style"))
    write(small.root, source_of("bad"), "---\nid: [\n---\nx\n")
    answer = editor.rules_list(small, {})
    by_id = {r["id"]: r for r in answer["rules"]}
    assert by_id["no-print"] == {
        "id": "no-print", "source": source_of("no-print"), "kind": "grep", "mode": "block", "paths": ["app/**/*.py"], "owner": "@ana",
        "review_by": long_ago, "overdue": True, "why": "Because of no-print.", "description": "No print", "priority": "should",
        "message": "Use the logger", "pattern": "print\\(", "require": [], "command": "", "allowed": None,
    }
    assert by_id["needs-docs"]["require"] == ["docs/**"] and by_id["needs-docs"]["overdue"] is False
    assert by_id["style"]["kind"] == "guidance" and by_id["style"]["mode"] is None and by_id["style"]["owner"] is None
    assert by_id["lint"]["command"] == "python lint.py {files}" and by_id["lint"]["allowed"] is False
    Approvals(small).approve([c for c in inspect_rules(rule_files(small)).chunks if c.command])
    assert next(r for r in editor.rules_list(small, {})["rules"] if r["id"] == "lint")["allowed"] is True
    assert list(answer["broken"]) == [source_of("bad")] and "frontmatter" in answer["broken"][source_of("bad")]


def test_every_method_of_this_module_exists_and_answers_through_the_engine(small):
    names = [name for module, name in ELSEWHERE.values() if module == "editor"]
    assert len(names) == 10 and all(callable(getattr(editor, name)) for name in names)
    rules(small, GREP)
    c = Client(small)
    c.call("initialize", {})
    assert c.call("rules/forFile", {"path": "app/orders.py"})["result"]["rules"][0]["applies"] is True
    assert c.call("rules/forFile", {"path": "../x.py"})["error"]["code"] == -32602  # outside the project
    assert c.call("rules/forFile", {})["error"]["code"] == -32602
    assert c.call("check/changes", {})["result"]["outcome"] == "no_changes"


def test_asking_changes_nothing(small):
    """All but `rules/save`: not a file, not git's view of the project, and no approval."""
    rules(small, GREP, CHANGE, command_rule(f"{PYTHON} -c \"open('ran', 'w')\""))
    write(small.root, "app/orders.py", "print(1)\n")
    write(small.root, "app/new.py", "x = 1\n")
    before, status = everything(small), run_git(small.root, "status", "--porcelain", "--ignored")
    one = {"source": source_of("no-print")}
    for method, params in [
        ("rules_list", {}), ("rules_read", one), ("rules_draft", CLOCK), ("rules_draft", {**CLOCK, "id": "no-print", "replaces": one["source"]}),
        ("rules_mode", {**one, "mode": "trial"}), ("rules_replay", {"id": "no-print"}), ("rules_replay", {"rule": CLOCK}),
        ("rules_for_file", {"path": "app/new.py"}), ("check_file", {"path": "app/new.py"}), ("check_changes", {}),
        ("check_changes", {"paths": ["app"], "whole": True, "runCommands": True, "rulesFrom": "base", "base": "HEAD"}), ("approvals_list", {}),
    ]:
        answer = getattr(editor, method)(small, params)
        json.dumps(answer)
        assert answer.get("ok", True) is True, (method, answer)
        assert everything(small) == before, method
    assert run_git(small.root, "status", "--porcelain", "--ignored") == status and not Approvals(small).path.exists()


def test_the_protocol_page_names_every_method(small):
    page = (Path(__file__).parents[1] / "docs/engine.md").read_text(encoding="utf-8")
    assert not [m for m in Client(small).engine.methods if f"| `{m}` |" not in page]


# --- a rule as a form ---


ROUND = [
    GREP, TRIAL, CHANGE, rule("style"),
    rule("anywhere", "{kind: grep, pattern: 'x\\(', message: No x}", paths=""),
    rule("web", "{kind: grep, pattern: 'x\\(', message: No x}", paths="['src/**/*.{js,jsx,ts,tsx}', 'lib/*.js']"),
    rule("explicit", "{kind: grep, pattern: 'x\\(', message: No x, mode: block}"),  # what no mode means
    rule("sharp", "{kind: grep, pattern: 'a#b', message: 'Not #1'}"),  # a # that starts no comment
    rule("one-path", "{kind: change, require: 'docs/**', message: 'Update it'}", paths="app/**, lib/**"),
    rule("fixed", """{kind: grep, pattern: 'datetime\\.now\\(', message: 'No', fix: {find: 'datetime.now(', replace: ' clock.now('}}"""),
    rule("owned", extra="owner: '@ana'\nreview_by: 2027-06-30\ndescription: |\n  Two lines of\n  description\n"),
    "---\nid: body\nwhy: w\n---\n# Title\n\n- one\n- two\n\n```python\nx = 1  # not a comment of the settings\n```\n",
    "Just text, no settings at all.\n",
]


@pytest.mark.parametrize("text", ROUND)
@pytest.mark.parametrize("ending", ["\n", "\r\n"])
def test_a_rule_the_form_can_hold_comes_out_as_it_was(folder, text, ending):
    (folder.root / ".context/rules/one.md").write_bytes(text.replace("\n", ending).encode())
    read = editor.rules_read(folder, {"source": ".context/rules/one.md"})
    assert read["ok"] and read["editable"] and read["reason"] == "", read["reason"]
    assert read["source"] == ".context/rules/one.md" and read["text"] == text.replace("\n", ending)
    was, now = parse_text(text, "one.md"), parse_text(editor.draft_of(read["fields"]).text(), "one.md")
    assert (now.id, now.paths, now.why.strip(), now.requires, now.trial) == (was.id, was.paths, was.why.strip(), was.requires, was.trial)
    assert now.body.strip() == was.body.strip() and (now.owner, now.review_by) == (was.owner, was.review_by)
    assert (now.enforce or {}).get("pattern") == (was.enforce or {}).get("pattern")
    assert (now.enforce or {}).get("fix") == (was.enforce or {}).get("fix")


@pytest.mark.parametrize("text, named", [
    (rule("a", extra="priority: must\ntags: [x]\n"), "`priority` and `tags`"),
    (rule("a", extra="type: rule\n"), "`type`"),  # the default, but written on purpose
    (rule("a", extra="scope: global\n"), "`scope`"),
    (rule("a", "{kind: grep, pattern: 'x', message: m, note: hi}"), "`enforce.note`"),
    (rule("a", extra="# keep this in step with the wiki\n"), "# keep this in step with the wiki"),
    (rule("a", extra="owner: ana # until June\n"), "# until June"),
    (rule("a", extra="description: | # odd\n  text\n"), "# odd"),
    (rule("a", extra="description: &d text\n"), "anchors"),
    (rule("a", extra="why: Another reason.\n"), "`why` twice"),
    (rule("a", extra="owner: [ana, bo]\n"), "`owner`"),
    (rule("NotAnId"), "`NotAnId`"),
    (rule("a", paths="['!app/x.py']"), "leave files out"),
    (rule("a", paths="['./app/**']"), "`paths`"),
    (rule("a", extra=f"description: {'long ' * 60}\n"), "`description`"),
    (rule("a", "{kind: grep, pattern: '(', message: m}"), "not a valid regular expression"),
    (rule("a", "{kind: grep, pattern: 'x', message: m, fix: {find: 'x', replace: 'y', all: true}}"), "`enforce.fix`"),
    (rule("a", "{kind: grep, pattern: 'x', message: m, fix: clock}"), "`enforce.fix`"),
    (rule("a", extra="enforce: {}\n"), "`enforce`"),
    ("---\nid: a\nwhy: w\n---\n    code first\n", "text below"),
    (command_rule("ruff check {files}"), "runs a command"),
    (rule("a", "{kind: magic}"), "`enforce`"),
    ("---\nid: [\n---\nx\n", "can't be read"),
])
def test_what_the_form_would_lose_is_named_and_not_editable(folder, text, named):
    write(folder.root, ".context/rules/a.md", text)
    before = everything(folder)
    read = editor.rules_read(folder, {"source": ".context/rules/a.md"})
    assert read["ok"] and not read["editable"] and named in read["reason"], read["reason"]
    assert read["text"].encode() == before[".context/rules/a.md"]  # as it is, also its line endings
    refused = editor.rules_draft(folder, {**CLOCK, "id": "a", "replaces": ".context/rules/a.md"})
    assert refused["ok"] is False and read["reason"] in refused["error"]  # also if the client asks anyway
    assert everything(folder) == before


def test_only_rule_files_of_the_project_are_read(small, tmp_path):
    rules(small, GREP)
    write(small.root, ".context/core.md", "Core.\n")
    write(small.root, ".context/rules/_draft.md", rule("draft"))
    write(tmp_path, "outside.md", rule("outside"))
    for source, said in [
        ("app/orders.py", "not a rule file"), ("../outside.md", "not a rule file"), (str(tmp_path / "outside.md"), "not a rule file"),
        (".context/../../outside.md", "not a rule file"), (".context/rules/none.md", "no file"), (".context/core.md", "not a rule"), ("", "not a rule file"),
    ]:
        read = editor.rules_read(small, {"source": source})
        assert read["ok"] is False and said in read["error"], (source, read)
        assert editor.rules_mode(small, {"source": source, "mode": "trial"})["ok"] is False
    for source in (".context/rules/no-print.md", ".context\\rules\\no-print.md", str(small.root / ".context/rules/no-print.md")):
        assert editor.rules_read(small, {"source": source})["source"] == ".context/rules/no-print.md"
    draft = editor.rules_read(small, {"source": ".context/rules/_draft.md"})
    assert not draft["editable"] and "Rename it" in draft["reason"]
    try:
        os.symlink(tmp_path / "outside.md", small.root / ".context/rules/linked.md")
    except OSError:
        return  # Windows without the right to make links
    assert "link" in editor.rules_read(small, {"source": ".context/rules/linked.md"})["error"]


def test_the_text_a_pattern_was_made_from_is_found_again():
    for text in ("datetime.now()", "TODO", "a.*b", "x = 1", "print("):
        assert literal_pattern(literal_of(literal_pattern(text))) == literal_pattern(text)
    assert literal_of(literal_pattern("datetime.now()")) == "datetime.now()"
    for pattern in (r"\bprint\(", r"^\s*print\(", "", "a|b", r"x\d"):
        assert literal_of(pattern) == ""


def test_commas_inside_braces_do_not_split_a_path():
    assert clean_paths(["src/**/*.{js,jsx}, lib/*.py", "**/*.{test,spec}.{js,ts}"]) == ["src/**/*.{js,jsx}", "lib/*.py", "**/*.{test,spec}.{js,ts}"]


# --- drafts ---


def test_a_draft_says_what_it_is_about_and_writes_nothing(small):
    before = everything(small)
    draft = editor.rules_draft(small, CLOCK)
    assert draft["ok"] and draft["id"] == "use-clock" and draft["path"] == source_of("use-clock")
    assert draft["pattern"] == r"(?<![\w.])datetime\.now\(" and "mode: trial" in draft["text"]
    assert draft["files"] == {"matched": 2, "of": 4, "examples": ["app/orders.py", "app/util.py"]} and draft["warnings"] == []
    everywhere = editor.rules_draft(small, {**CLOCK, "paths": []})
    assert everywhere["files"]["matched"] == 4 and any("about every file" in w for w in everywhere["warnings"])
    assert any("match every file" in w for w in editor.rules_draft(small, {**CLOCK, "paths": ["**"]})["warnings"])
    assert any("matches no files" in w for w in editor.rules_draft(small, {**CLOCK, "paths": ["lib/**"]})["warnings"])
    for n in range(40):
        write(small.root, f"app/part{n}.py", "x = 1\n")
    broad = editor.rules_draft(small, CLOCK)
    assert "its paths match 42 of the project's 44 files" in broad["warnings"] and len(broad["files"]["examples"]) == 5
    assert set(everything(small)) - set(before) == {f"app/part{n}.py" for n in range(40)}


@pytest.mark.parametrize("change, field, said", [
    ({"id": "Not An Id"}, "id", "can't be a rule id"),
    ({"id": "taken"}, "id", "already exists"),
    ({"id": "used"}, "id", "already has the id"),
    ({"why": " "}, "why", "why the rule matters"),
    ({"message": ""}, "message", "what to do instead"),
    ({"literal": "", "pattern": "("}, "pattern", "not a valid regular expression"),
    ({"literal": "", "pattern": "x*"}, "pattern", "empty line"),
    ({"literal": ""}, "pattern", "needs a pattern"),
    ({"pattern": "something else"}, "pattern", "not both"),
    ({"paths": ["../x"]}, "paths", "not inside the project"),
    ({"kind": "change"}, "require", "which files must change too"),
    ({"kind": "change", "require": ["!x"]}, "require", "leave files out"),
    ({"kind": "lint"}, "kind", "written by hand"),
    ({"review_by": "2027-02-30"}, "review_by", "YYYY-MM-DD"),
    ({"why": "password = 'hunter2hunter2'"}, "", "password"),
    ({"fix_replace": "clock.now("}, "fix_find", "which text"),
    ({"fix_find": "a\nb", "fix_replace": "c"}, "fix_find", "line break"),
    ({"fix_find": "a", "fix_replace": "b\r"}, "fix_replace", "line break"),
    ({"fix_find": "a", "fix_replace": "a"}, "fix_replace", "same text"),
    ({"fix_find": "datetime.now(", "fix_replace": "datetime.now(tz, "}, "fix_replace", "still matches"),
    ({"kind": "guidance", "fix_find": "a", "fix_replace": "b"}, "fix_find", "Only a rule that looks for something"),
])
def test_a_draft_that_cannot_be_saved_says_why_and_where(small, change, field, said):
    write(small.root, source_of("taken"), "keep me\n")
    write(small.root, ".context/rules/other-name.md", rule("used"))
    before = everything(small)
    for ask in (editor.rules_draft, editor.rules_save):
        answer = ask(small, {**CLOCK, **change})
        assert answer["ok"] is False and answer["field"] == field and said in answer["error"], answer
    assert everything(small) == before


def test_a_new_version_of_a_rule_keeps_its_file_and_its_id(small):
    write(small.root, ".context/rules/clock.md", rule("use-clock", "{kind: grep, pattern: 'now', message: m}"))
    write(small.root, source_of("other"), rule("other"))
    before = everything(small)
    assert "already has the id" in editor.rules_draft(small, CLOCK)["error"]
    new = editor.rules_draft(small, {**CLOCK, "replaces": ".context/rules/clock.md"})
    assert new["ok"] and new["path"] == ".context/rules/clock.md" and "datetime" in new["text"]
    renamed = editor.rules_draft(small, {**CLOCK, "id": "clocks", "replaces": ".context/rules/clock.md"})
    assert renamed["ok"] is False and renamed["field"] == "id" and "must stay 'use-clock'" in renamed["error"]
    assert "no file" in editor.rules_draft(small, {**CLOCK, "replaces": ".context/rules/gone.md"})["error"]
    assert "not a rule file" in editor.rules_draft(small, {**CLOCK, "replaces": "app/orders.py"})["error"]
    saved = editor.rules_save(small, {**CLOCK, "replaces": ".context/rules/clock.md"})
    assert saved["ok"] is False and "Only new rules" in saved["error"]
    assert everything(small) == before


def test_saving_writes_one_new_file(small, tmp_path):
    before = everything(small)
    assert editor.rules_save(small, {**CLOCK, "fix_find": "datetime.now(", "fix_replace": "clock.now("}) == {"ok": True, "path": source_of("use-clock")}
    after = everything(small)
    assert set(after) - set(before) == {source_of("use-clock")} and {k: after[k] for k in before} == before
    meta, _ = split_frontmatter(after[source_of("use-clock")].decode())
    assert meta["enforce"]["fix"] == {"find": "datetime.now(", "replace": "clock.now("} and meta["enforce"]["mode"] == "trial"
    assert "already exists" in editor.rules_save(small, CLOCK)["error"] and everything(small) == after
    shutil.rmtree(small.root / ".context")
    outside = tmp_path / "elsewhere"
    (outside / "rules").mkdir(parents=True)
    try:
        os.symlink(outside, small.root / ".context", target_is_directory=True)
    except OSError:
        return
    assert "link" in editor.rules_save(small, CLOCK)["error"] and not list((outside / "rules").iterdir())


def test_what_older_clients_send_still_works(small):
    """Before 0.15: no kind, a literal or a pattern, and `instead` for the id."""
    draft = editor.rules_draft(small, {"literal": "datetime.now()", "instead": "clock.now()", "message": "Use clock.now().", "why": "w"})
    assert draft["ok"] and draft["path"] == source_of("use-clock-now") and "kind: grep" in draft["text"] and "mode: trial" in draft["text"]
    guidance = editor.rules_draft(small, {"id": "calm", "text": "Keep calm.", "why": "w"})
    assert guidance["ok"] and "enforce" not in guidance["text"]


# --- the mode ---


BLOCK_STYLE = """---
id: a   # the id
why: "Because"
enforce:
    # what it looks for
    kind: grep   # one line at a time
    pattern: 'x\\('
    mode: "trial"  # until March
    message: >-
      Use y
      instead
---
Body with `mode: trial` in it.
"""


@pytest.mark.parametrize("text, mode, expected", [
    (BLOCK_STYLE, "block", BLOCK_STYLE.replace('mode: "trial"  #', 'mode: "block"  #')),
    (BLOCK_STYLE.replace('    mode: "trial"  # until March\n', ""), "trial",
     BLOCK_STYLE.replace('    mode: "trial"  # until March\n', "").replace("at a time\n", "at a time\n    mode: trial\n")),
    (GREP, "trial", GREP.replace("Use the logger}", "Use the logger, mode: trial}")),
    (TRIAL, "block", TRIAL.replace("mode: trial", "mode: block")),
    (command_rule("ruff"), "trial", command_rule("ruff").replace('"Lint failed"}', '"Lint failed", "mode": "trial"}')),
    (CHANGE.replace("message: Update the docs", "require_note: 1"), "trial",
     CHANGE.replace("message: Update the docs", "require_note: 1, mode: trial")),
    (GREP.replace("{", "{\n  ").replace("}", " # so\n  }"), "trial",
     GREP.replace("{", "{\n  ").replace("}", ", mode: trial # so\n  }")),
])
@pytest.mark.parametrize("ending", ["\n", "\r\n"])
def test_only_the_mode_changes(folder, text, mode, expected, ending):
    (folder.root / ".context/rules/a.md").write_bytes(text.replace("\n", ending).encode())
    before = everything(folder)
    changed = editor.rules_mode(folder, {"source": ".context/rules/a.md", "mode": mode})
    assert changed == {"ok": True, "before": text.replace("\n", ending), "text": expected.replace("\n", ending)}
    assert parse_text(changed["text"], "a.md").trial is (mode == "trial")
    assert everything(folder) == before


def test_a_mode_that_cannot_be_changed_safely_is_left_to_a_person(folder):
    def ask(text: str, mode: str = "trial") -> dict:
        (folder.root / ".context/rules/a.md").write_bytes(text.encode())
        return editor.rules_mode(folder, {"source": ".context/rules/a.md", "mode": mode})

    assert ask(GREP, "block") == {"ok": True, "before": GREP, "text": GREP}  # it blocks already
    shared = "---\nid: a\nenforce: &e {kind: grep, pattern: x, mode: block}\nother: *e\n---\nx\n"
    assert "by hand" in ask(shared)["error"]  # it would change the other one too
    assert "by hand" in ask("---\nid: a\nenforce: {pattern: x}\n---\nx\n")["error"]
    assert "no check" in ask(rule("a"))["error"]
    assert "can't be read" in ask("---\nid: [\n---\nx\n")["error"]
    assert "block or trial" in ask(GREP, "warn")["error"]


# --- the past ---


@pytest.mark.slow
def test_a_rule_or_a_draft_is_tried_on_past_commits(small):
    commit(small.root, "Print a lot", {"app/orders.py": "".join(f"print({n})\n" for n in range(8)) + f"print('{'x' * 500}')\n"}, 1_700_200_000)
    rules(small, GREP, CHANGE, command_rule("ruff"), rule("style"))
    before = everything(small)
    past = editor.rules_replay(small, {"id": "no-print", "n": 50})
    assert past["ok"] and (past["rule"], past["asked"], past["commits"], past["relevant"]) == ("no-print", 50, 3, 2)
    assert past["flagged_total"] == 1 and past["lines_total"] == 9 and past["today"] == 9 and past["today_files"] == 1 and past["whole"] is False
    assert past["flagged"][0]["subject"] == "Print a lot" and len(past["flagged"][0]["hits"]) == 5
    assert past["flagged"][0]["hits"][0] == {"file": "app/orders.py", "line": 1, "text": "print(0)"}
    assert any("not proven mistakes" in n for n in past["notes"]) and any("only 3 commits" in n for n in past["notes"])

    draft = editor.rules_replay(small, {"rule": {"kind": "grep", "pattern": "def total", "paths": ["app/**"]}})  # no id, no why yet
    assert draft["ok"] and draft["flagged_total"] == 1 and draft["asked"] == 200
    whole = editor.rules_replay(small, {"id": "needs-docs"})
    assert whole["whole"] and any("judged on its own" in n for n in whole["notes"])
    nowhere = editor.rules_replay(small, {"rule": {**CLOCK, "paths": ["lib/**"]}})
    assert nowhere["relevant"] == 0 and any("says nothing about the rule" in n for n in nowhere["notes"])
    assert editor.rules_replay(small, {"id": "no-print", "n": 99_999})["asked"] == 1000

    for params, said in [({"id": "lint"}, "runs a command"), ({"id": "style"}, "no `enforce` check"), ({"id": "nope"}, "no rule called"),
                         ({"rule": {"kind": "grep", "pattern": "("}}, "not a valid regular expression")]:
        answer = editor.rules_replay(small, params)
        assert answer["ok"] is False and said in answer["error"]
    assert everything(small) == before


def test_there_may_be_no_past(tmp_path):
    folder = Project((tmp_path / "plain").resolve())
    write(folder.root, source_of("no-print"), GREP)
    assert "not a git repository" in editor.rules_replay(folder, {"id": "no-print"})["error"]
    git(folder.root, "init", "-q")
    assert "no commits yet" in editor.rules_replay(folder, {"id": "no-print"})["error"]
    write(folder.root, source_of("bad"), rule("bad", "{kind: grep}"))
    assert "needs a pattern" in editor.rules_replay(folder, {"id": "bad"})["error"]


# --- which rules are about a file ---


def test_which_rules_are_about_a_file_and_why(small):
    write(small.root, source_of("no-print"), GREP)
    write(small.root, source_of("needs-docs"), CHANGE)
    write(small.root, source_of("all"), rule("all", "{kind: grep, pattern: x}", paths=""))
    write(small.root, source_of("calm"), rule("calm", paths=""))
    write(small.root, source_of("topic"), rule("topic", paths="", extra="scope: path\n"))
    (small.root / "app/logo.bin").write_bytes(b"\0\1")

    def about(path: object) -> dict[str, tuple[bool, str]]:
        return {r["id"]: (r["applies"], r["why"]) for r in editor.rules_for_file(small, {"path": str(path)})["rules"]}

    code = about(small.root / "app/orders.py")
    assert code["no-print"] == (True, "matches app/**/*.py") and code["all"] == (True, "is about every file") and code["calm"][0]
    assert "prompts about its subject" in code["topic"][1]
    guide = about("docs/guide.md")
    assert guide["no-print"] == (False, "its paths don't match this file") and "asks for" in guide["needs-docs"][1]
    assert about("app/logo.bin")["all"] == (False, "is about every text file, and this one is not text")
    assert about(source_of("all"))["all"] == (False, "is about every file except the rules themselves")
    assert about("app/not_there_yet.py")["no-print"][0]
    assert editor.rules_for_file(small, {"path": "app/../app/util.py"})["path"] == "app/util.py"


# --- checks: every outcome ---


def test_the_outcomes_of_checking_a_file(small):
    def outcome(text: str | None = None) -> dict:
        if text is not None:
            write(small.root, "app/orders.py", text)
        return editor.check_file(small, {"path": str(small.root / "app/orders.py")})

    assert outcome("a = 1\n")["outcome"] == "no_rules"
    rules(small, GREP, TRIAL)
    write(small.root, "app/orders.py", "a = 1\nprint(a)  # TODO\n")
    found = outcome()
    assert found["outcome"] == "findings" and found["complete"] and found["failed"] and found["rules"] == ["no-print", "no-todo"]
    assert found["violations"][0] == {
        "rule_id": "no-print", "message": "Use the logger", "file": "app/orders.py", "line": 2, "trial": False,
        "why": "Because of no-print.", "owner": None, "kind": "grep", "fix": None,
    }
    trial = outcome("a = 1  # TODO\n")
    assert trial["outcome"] == "trial" and not trial["failed"] and trial["violations"][0]["trial"]
    passed = outcome("b = 1\n")
    assert passed["outcome"] == "passed" and passed["complete"] and passed["unchecked"] == [] and "No new problems" in passed["summary"]

    write(small.root, source_of("needs-docs"), CHANGE)
    partial = outcome()
    assert partial["outcome"] == "partial" and not partial["complete"]
    assert [(u["rule_id"], u["reason"], u["source"]) for u in partial["unchecked"]] == [("needs-docs", "whole_change", source_of("needs-docs"))]
    (small.root / source_of("needs-docs")).unlink()
    write(small.root, source_of("bad"), "---\nid: [\n---\nx\n")
    broken = outcome()
    assert broken["outcome"] == "partial" and [(u["reason"], u["source"]) for u in broken["unchecked"]] == [("unreadable", source_of("bad"))]
    assert broken["not_checked"][0]["source"] == source_of("bad")  # as before 0.15


def test_nothing_checked_has_a_reason_and_is_never_a_pass(small, tmp_path):
    rules(small, GREP)

    def ask(path: str) -> dict:
        answer = editor.check_file(small, {"path": path})
        assert answer["violations"] == [] and not answer["complete"] and answer["nothing_checked"] and "Nothing was checked" in answer["summary"]
        return answer

    assert ask("app/orders.py")["outcome"] == "no_changes"
    write(small.root, "docs/guide.md", "Guide\nprint(1)\n")
    assert ask("docs/guide.md")["outcome"] == "not_applicable"
    write(small.root, "secret/plan.py", "print(1)\n")
    ignored = ask("secret/plan.py")
    assert ignored["outcome"] == "not_checked" and "ignored" in ignored["note"]
    missing = ask("app/gone.py")
    assert missing["outcome"] == "not_checked" and "no file" in missing["note"]
    assert ask("app")["outcome"] == "not_checked"

    write(small.root, source_of("no-print"), CHANGE.replace("needs-docs", "no-print"))
    write(small.root, "app/orders.py", "a = 1\n")
    whole = ask("app/orders.py")
    assert whole["outcome"] == "not_checked" and whole["unchecked"][0]["reason"] == "whole_change"  # a rule is about it, but can't say
    write(small.root, source_of("no-print"), "---\nid: no-print\nenforce: nonsense\n---\nx\n")
    assert ask("app/orders.py")["outcome"] == "not_checked"  # the broken file may well hold a check

    plain = Project((tmp_path / "plain").resolve())
    write(plain.root, source_of("no-print"), GREP)
    write(plain.root, "app/a.py", "print(1)\n")
    here = editor.check_file(plain, {"path": "app/a.py"})
    assert here["outcome"] == "not_checked" and "not a git repository" in here["note"] and here["violations"] == []


@pytest.mark.slow
def test_paths_outside_the_project_are_refused(small, tmp_path):
    rules(small, GREP)
    write(tmp_path, "outside.py", "print(1)\n")
    write(tmp_path, "app-old/x.py", "print(1)\n")
    for path in ("../outside.py", str(tmp_path / "outside.py"), str(tmp_path / "app-old/x.py"), "app/../../outside.py", ""):
        with pytest.raises(ValueError, match="outside the project|Name a file"):
            editor.check_file(small, {"path": path})
        with pytest.raises(ValueError, match="outside the project|Name a file"):
            editor.check_changes(small, {"paths": ["app/orders.py", path]})
        with pytest.raises(ValueError, match="outside the project|Name a file"):
            editor.rules_for_file(small, {"path": path})
    write(small.root, "app/orders.py", "print(1)\n")
    inside = [small.root / "app/orders.py", os.path.join("app", "orders.py"), "./app/orders.py"]
    for path in inside:  # on Windows with \, elsewhere with /
        assert editor.check_changes(small, {"paths": [str(path)]})["files"] == ["app/orders.py"]
    assert editor.check_file(small, {"path": str(small.root / "app/orders.py")})["outcome"] == "findings"


# --- the whole change ---


@pytest.mark.slow
def test_checking_the_change(small):
    rules(small, GREP, CHANGE)
    before = everything(small)
    nothing = editor.check_changes(small, {})
    assert nothing["outcome"] == "no_changes" and nothing["base"]["name"] == "your last commit" and nothing["untracked"] == []
    write(small.root, "app/orders.py", "x = 1\n")
    write(small.root, "app/new.py", "print(1)\n")
    data = editor.check_changes(small, {})
    assert {v["rule_id"] for v in data["violations"]} == {"no-print", "needs-docs"} and data["complete"]
    assert data["untracked"] == ["app/new.py"] and sorted(data["files"]) == ["app/new.py", "app/orders.py"]
    assert [v["kind"] for v in data["violations"] if v["rule_id"] == "needs-docs"] == ["change"]
    write(small.root, "docs/guide.md", "New\n")
    write(small.root, "app/new.py", "y = 1\n")
    assert editor.check_changes(small, {})["outcome"] == "passed"

    some = editor.check_changes(small, {"paths": ["app/orders.py"]})
    assert some["outcome"] == "partial" and some["files"] == ["app/orders.py"] and some["unchecked"][0]["reason"] == "whole_change"
    assert editor.check_changes(small, {"paths": []})["outcome"] == "not_checked"  # nothing named is not everything
    write(small.root, "secret/plan.py", "print(1)\n")
    assert "ignored" in editor.check_changes(small, {"paths": ["secret/plan.py"]})["note"]
    (small.root / source_of("needs-docs")).unlink()
    both = editor.check_changes(small, {"paths": ["app/orders.py", "secret/plan.py"]})
    assert both["outcome"] == "partial" and not both["complete"] and any("secret/plan.py" in n for n in both["notes"])
    write(small.root, "app/old.py", "print('old')\n")
    git(small.root, "add", "-A")
    git(small.root, "commit", "-q", "-m", "x")
    assert editor.check_changes(small, {"base": "HEAD"})["outcome"] == "no_changes"
    assert editor.check_changes(small, {"base": "HEAD~1"})["base"]["name"] == "HEAD~1"
    assert editor.check_changes(small, {"paths": ["app"], "whole": True})["outcome"] == "findings"
    assert editor.check_changes(small, {"base": "HEAD~1", "rulesFrom": "base"})["rules_from"].startswith("HEAD~1")
    assert {k: v for k, v in everything(small).items() if k in before and k.startswith(".context")} == {
        k: v for k, v in before.items() if k.startswith(".context") and "needs-docs" not in k}


@pytest.mark.slow
def test_no_base_is_an_answer_not_a_crash(small):
    rules(small, GREP)
    for params in ({"base": "no-such-branch"}, {"base": "--output=x"}, {"rulesFrom": "no-such-branch"}, {"paths": ["app/none.py"], "whole": True}):
        answer = editor.check_changes(small, params)
        assert answer["outcome"] == "not_checked" and answer["note"] and not answer["complete"] and answer["violations"] == []
    git(small.root, "switch", "-q", "--orphan", "alone")
    commit(small.root, "Another start", {"app/a.py": "x = 1\n"}, 1_700_300_000)
    git(small.root, "branch", "-q", "-f", "elsewhere")
    git(small.root, "switch", "-q", "--orphan", "again")
    commit(small.root, "And another", {"app/b.py": "x = 1\n"}, 1_700_300_100)
    answer = editor.check_changes(small, {"base": "elsewhere"})
    assert answer["outcome"] == "not_checked" and "no common history" in answer["note"]
    with pytest.raises(ValueError, match="list"):
        editor.check_changes(small, {"paths": "app/orders.py"})


# --- commands ---


@pytest.fixture
def linted(small) -> Project:
    """A rule that runs a script of the project, which leaves a mark when it did."""
    write(small.root, "tools/lint.py", "open('ran', 'a').close()\n")
    rules(small, command_rule(f"{PYTHON} tools/lint.py"))
    write(small.root, "app/orders.py", "x = 1\n")
    return small


def allow(project: Project) -> None:
    """As a person does with `tiffinai approve`."""
    Approvals(project).approve([c for c in inspect_rules(rule_files(project)).chunks if c.command])


def test_no_command_runs_unless_it_was_allowed_and_asked_for(linted):
    ran = linted.root / "ran"
    for params in ({}, {"runCommands": False}, {"runCommands": "yes"}, {"runCommands": True}):
        answer = editor.check_changes(linted, params)
        assert answer["outcome"] == "approval_needed" and not answer["complete"] and answer["unchecked"][0]["reason"] == "approval"
        assert "tools/lint.py" in answer["unchecked"][0]["detail"] and answer["not_checked"][0]["rule_id"] == "lint"
    assert editor.check_file(linted, {"path": "app/orders.py"})["outcome"] == "approval_needed" and not ran.exists()

    allow(linted)
    for answer in (editor.check_file(linted, {"path": "app/orders.py"}), editor.check_changes(linted, {})):
        assert not ran.exists()
        assert answer["outcome"] == "not_checked" and "runs none" in answer["nothing_checked"]  # you did allow it: nothing to approve
        assert answer["unchecked"][0]["reason"] == "did_not_finish" and "runs no commands" in answer["unchecked"][0]["detail"]
    done = editor.check_changes(linted, {"runCommands": True})
    assert ran.exists() and done["outcome"] == "passed" and done["complete"] and done["rules"] == ["lint"]

    ran.unlink()
    write(linted.root, "tools/lint.py", "open('ran', 'a').close()  # and something else\n")
    again = editor.check_changes(linted, {"runCommands": True})
    assert again["outcome"] == "approval_needed" and not ran.exists()  # a yes is for that command and that file
    assert editor.approvals_list(linted, {})["commands"][0]["state"] == "changed"


def test_a_command_that_did_not_finish_is_never_complete(linted):
    write(linted.root, source_of("lint"), command_rule("exit 127"))
    allow(linted)
    answer = editor.check_changes(linted, {"runCommands": True})
    assert answer["outcome"] == "findings" and not answer["complete"]
    assert [u["reason"] for u in answer["unchecked"]] == ["did_not_finish"]


def test_in_ci_a_saved_yes_does_not_count(linted, monkeypatch):
    allow(linted)
    monkeypatch.setenv("CI", "true")
    assert editor.check_changes(linted, {"runCommands": True})["outcome"] == "not_checked" and not (linted.root / "ran").exists()


def test_the_commands_are_shown_as_they_are(linted):
    write(linted.root, "package.json", '{"scripts": {"lint": "eslint ."}}')
    write(linted.root, source_of("odd"), command_rule("npm run lint \u202e# ok", "odd").replace("why:", "description: \"Looks\\u00ad fine\"\nwhy:"))
    write(linted.root, source_of("no-print"), GREP)
    commands = {c["id"]: c for c in editor.approvals_list(linted, {})["commands"]}
    assert set(commands) == {"lint", "odd"} and commands["lint"]["files"] == ["tools/lint.py"] and commands["lint"]["state"] == "waiting"
    assert commands["odd"]["command"] == "npm run lint \\u202e# ok" and commands["odd"]["files"] == ["package.json"]
    assert commands["odd"]["description"] == "Looks\\u00ad fine"
    before = everything(linted)
    allow(linted)
    assert {c["state"] for c in editor.approvals_list(linted, {})["commands"]} == {"allowed"} and everything(linted) == before


def test_no_method_approves_anything():
    assert not [m for m in ELSEWHERE if "approv" in m and m != "approvals/list"]
    assert ".approve(" not in Path(editor.__file__).read_text(encoding="utf-8")


# --- the fix ---


FIX = "{kind: grep, pattern: '(?<![\\w.])datetime\\.now\\(', message: 'Use clock.now()', fix: {find: 'datetime.now(', replace: 'clock.now('}}"


def fixes(text: str, *lines: str) -> list[tuple[str, str] | None]:
    """For each line on its own, the fix that the check of a new file with it offers."""
    chunk = parse_text(text, "x.md")
    changes = [FileChange(f"app/{n}.py", [Hunk(1, [line])], old="") for n, line in enumerate(lines)]
    found = {v.file: v.fix for v in check(Project(Path.cwd()), [chunk], changes, lambda _rule: False).violations}
    assert len(found) == len(lines)  # each is flagged, with or without a fix
    return [fix and (fix.before, fix.after) for fix in found.values()]


def test_a_fix_is_offered_only_where_it_is_certain():
    assert fixes(
        rule("use-clock", FIX),
        "\tat = datetime.now(tz)  # é",
        "a = datetime.now() - datetime.now()",  # which of the two?
        "a = datetime.now(x.datetime.now())",  # the text is there twice, though the rule flags one
        "\ufeffa = datetime.now()",  # the mark at the start of a file is no part of its first line
        "a = datetime.now()  # \x0c",  # an editor may see two lines there
        "a = datetime.now()  # caf\ufffd",  # the file is not UTF-8, so this is not what it says
    ) == [("\tat = datetime.now(tz)  # é", "\tat = clock.now(tz)  # é"), None, None, ("a = datetime.now()", "a = clock.now()"), None, None]
    assert fixes(
        rule("use-clock", "{kind: grep, pattern: 'now\\(', message: m, fix: {find: 'datetime.now(', replace: 'clock.time('}}"),
        "a = datetime.now(now())",  # the rule would still flag the line
        "a = now()",  # nothing to find
        "a = datetime.now(b)",
    ) == [None, None, ("a = datetime.now(b)", "a = clock.time(b)")]
    assert fixes(rule("no-aa", "{kind: grep, pattern: 'aa', message: m, fix: {find: aa, replace: b}}"), "xaax", "aaa") == [("xaax", "xbx"), None]


def test_a_fix_reaches_the_editor_without_the_line_break(small):
    rules(small, rule("use-clock", FIX))
    (small.root / "app/new.py").write_bytes(b"a = datetime.now()  # caf\xe9\r\nb = datetime.now()\r\n")
    found = editor.check_file(small, {"path": "app/new.py"})["violations"]
    assert [v["fix"] for v in found] == [None, {"before": "b = datetime.now()", "after": "b = clock.now()"}]


@pytest.mark.parametrize("fix, problem", [
    ("clock", "two texts"), ("{find: 'print('}", "two texts"), ("{find: 'print(', replace: 5}", "two texts"),
    ("{find: 'print(', replace: 'log(', regex: true}", "two texts"), ("", "two texts"), ("{find: '', replace: 'log('}", "which text"),
    ("{find: 'print(', replace: 'print(a'}", "still matches"), ("{find: 'print(', replace: 'print('}", "same text"),
    ('{find: "print(", replace: "log(\\n"}', "line break"),
])
def test_a_fix_that_cannot_work_is_a_warning_and_the_check_still_runs(fix, problem):
    text = rule("no-print", f"\n  kind: grep\n  pattern: 'print\\('\n  message: Use the logger\n  fix: {fix}")
    result = inspect_rules({source_of("no-print"): text.encode()})
    assert result.errors == [] and len(result.warnings) == 1
    assert "enforce.fix is ignored; the check still runs" in result.warnings[0] and problem in result.warnings[0]
    assert fixes(text, "print(1)") == [None]


def test_a_fix_is_for_grep_rules_only(small):
    text = rule("needs-docs", "{kind: change, require: ['docs/**'], message: m, fix: {find: a, replace: b}}")
    result = inspect_rules({source_of("needs-docs"): text.encode()})
    assert result.errors == [] and "only a grep rule can have a fix" in result.warnings[0]
    rules(small, text)
    write(small.root, "app/orders.py", "x = 1\n")
    assert [v["fix"] for v in editor.check_changes(small, {})["violations"]] == [None]


def test_a_fix_changes_nothing_that_people_and_agents_read(small):
    """The hooks and the MCP server send ``str(violation)`` and ``to_text``: the same with a fix as without."""
    write(small.root, "app/new.py", "a = datetime.now()\n")
    said = []
    for text in (rule("use-clock", FIX), rule("use-clock", FIX.split(", fix:")[0] + "}")):
        write(small.root, source_of("use-clock"), text)
        report = run_plan(make_plan(small, ["app/new.py"]), lambda _rule: False)
        said.append(([str(v) for v in report.result.violations], to_text(report), to_markdown(report)))
        data = json.loads(to_json(report))
        assert data["outcome"] == "findings" and data["violations"][0]["kind"] == "grep"  # the same words as the engine's
    assert said[0] == said[1] and said[0][0] == ["app/new.py:1: [use-clock] Use clock.now()"]


def test_a_draft_with_a_fix(small):
    checked = editor.rules_draft(small, {**CLOCK, "fix_find": "datetime.now(", "fix_replace": "clock.now("})
    assert checked["ok"] and "fix:" in checked["text"] and not checked["warnings"]
    assert any("puts nothing in its place" in w for w in editor.rules_draft(small, {**CLOCK, "fix_find": "datetime.now()", "fix_replace": ""})["warnings"])
    with pytest.raises(DraftError) as error:
        validate(small, Draft("a", "d", "w", "b", kind="change", require=["x"], message="m", fix_find="a", fix_replace="b"))
    assert error.value.field == "fix_find" and DraftError("just a message").field == ""


# --- what a slow pattern, an odd file or a big project may not do ---------------------------------------------


SLOW = r"^(\w+[ .]?)+;$"  # done with a line that ends in ; at once, and with this one not before tomorrow:
ENDLESS = "await this.repository.findOneOrFail(options)"


def test_a_fix_never_makes_the_hooks_or_a_form_wait_for_a_slow_pattern(small):
    """Reading the rules happens in every prompt hook, and a draft is checked at every key. Neither tries the pattern on
    the fix unless that is certain to end. Without that, this test does not fail: it never ends."""
    text = rule("slow", f"\n  kind: grep\n  pattern: '{SLOW}'\n  message: m\n  fix: {{find: 'x', replace: '{ENDLESS}'}}")
    assert inspect_rules({source_of("slow"): text.encode()}).rejected == {}
    assert editor.rules_draft(small, {"kind": "grep", "id": "z", "pattern": SLOW, "why": "w", "message": "m", "fix_find": "x", "fix_replace": ENDLESS})["ok"]
    change = FileChange("app/a.py", [Hunk(1, ["x;"])])  # nor do the hooks, which only show the message
    (found,) = check(Project(Path.cwd()), [parse_text(text, source_of("slow"))], [change], lambda _rule: False).violations
    assert str(found) == "app/a.py:1: [slow] m"


@pytest.mark.parametrize("data", ["\ufeffa = datetime.now()\r\n".encode("utf-16-le"), "\ufeffa = datetime.now()\n".encode("utf-16-be")])
def test_a_file_that_is_not_utf8_text_is_no_pass(small, data):
    """PowerShell writes UTF-16. Its lines can't be compared with a pattern, so nothing is known about them."""
    rules(small, rule("use-clock", FIX))
    (small.root / "app/win.py").write_bytes(data)
    one = editor.check_file(small, {"path": "app/win.py"})
    assert one["outcome"] == "not_checked" and not one["complete"] and "UTF-16" in one["unchecked"][0]["detail"]
    write(small.root, "app/fine.py", "a = 1\n")
    report = run_plan(make_plan(small), lambda _rule: False)
    assert "could not read app/win.py" in to_text(report) and "No new problems" not in to_text(report)
    git(small.root, "add", "-A")
    git(small.root, "commit", "-q", "-m", "x")
    with open(small.root / "app/win.py", "ab") as fh:
        fh.write("b = datetime.now()\n".encode("utf-16-le"))
    assert editor.check_file(small, {"path": "app/win.py"})["outcome"] == "not_checked"


def test_a_file_that_cannot_be_opened_is_no_pass(small, monkeypatch):
    rules(small, rule("use-clock", FIX))
    write(small.root, "app/locked.py", "a = datetime.now()\n")
    real = Path.read_bytes

    def read(self):
        if self.name == "locked.py":
            raise PermissionError(13, "in use")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", read)
    said = editor.check_file(small, {"path": "app/locked.py"})
    assert said["outcome"] == "not_checked" and "could not be opened" in said["unchecked"][0]["detail"]


def test_a_draft_looks_at_its_own_paths_only(small, monkeypatch):
    """With 200 rules and 20,000 files, looking at every rule's paths took 11 seconds, at every key."""
    from tiffinai import compile as build

    rules(small, *(rule(f"old-{n}", paths="['gone/**']") for n in range(5)))
    looked: list[str] = []
    real = build.any_glob_any
    monkeypatch.setattr(build, "any_glob_any", lambda files, pattern: looked.append(pattern) or real(files, pattern))
    said = editor.rules_draft(small, {"literal": "x()", "why": "w", "message": "m", "paths": ["nowhere/**"]})
    assert looked == ["nowhere/**"] and "path 'nowhere/**' matches no files" in said["warnings"]
