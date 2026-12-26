"""Rules tried out by the real checker on a throwaway project: every example, every template, and nothing left behind."""

import io
import json
import os
import re
import shutil
import tempfile
import time
from pathlib import Path

import pytest

from tiffinai import playground
from tiffinai.authoring import literal_pattern
from tiffinai.engine import Engine
from tiffinai.playground import examples_list, playground_test, templates_list
from tiffinai.project import Project
from tiffinai.templates import TEMPLATES

from .conftest import commit, write

NOW = {"kind": "grep", "literal": "now()", "message": "Use the clock.", "why": "Tests freeze it.", "paths": ["app/**"], "trial": False}


@pytest.fixture(autouse=True)
def folders(tmp_path_factory, monkeypatch) -> Path:
    """Where the throwaway projects go. Each test leaves it empty."""
    temp = tmp_path_factory.mktemp("temp")
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    yield temp
    assert list(temp.iterdir()) == []


@pytest.fixture
def nowhere(tmp_path) -> Project:
    """The editor may have no project open: an empty folder does."""
    return Project(tmp_path)


def tried(project, rule: dict, before: dict, after: dict, **more) -> dict:
    answer = playground_test(project, {"rule": rule, "before": before, "after": after}, **more)
    assert answer["ok"], answer
    return answer


def said(answer: dict) -> dict:
    return {(m["file"], m["line"]): (m["flagged"], m["reason"]) for m in answer["matches"]}


# --- examples and templates ---


@pytest.mark.parametrize("n", [pytest.param(n, id=t.id, marks=[pytest.mark.slow] if n else []) for n, (_, t, _) in enumerate(playground.EXAMPLES)])
def test_every_example_breaks_its_rule_and_its_fix_does_not(nowhere, n):
    example = examples_list(nowhere, {})["examples"][n]
    rule, before = example["rule"], example["before"]
    broken = tried(nowhere, rule, before, example["after"])
    assert broken["outcome"] == ("trial" if rule["trial"] else "findings") and broken["would_block"] is not rule["trial"]
    assert broken["violations"] and {v["rule_id"] for v in broken["violations"]} == {example["id"]} and broken["warnings"] == []
    assert all(v["message"] == rule["message"] and v["why"] == rule["why"] for v in broken["violations"])
    fixed = tried(nowhere, rule, before, example["fixed"])
    assert fixed["outcome"] == "passed" and fixed["violations"] == [] and not fixed["would_block"] and not any(m["flagged"] for m in fixed["matches"])
    assert example["title"] and example["limits"] and set(before) <= set(example["after"]) and set(before) <= set(example["fixed"])
    if example["id"] in ("use-clock", "no-any-cast"):  # these show that only new lines count
        assert [m["reason"] for m in broken["matches"] if not m["flagged"]] == ["was there before"]


@pytest.mark.slow
@pytest.mark.parametrize("n", range(len(TEMPLATES)), ids=[t.id for t in TEMPLATES])
def test_every_template_can_be_tried_as_it_is_listed(nowhere, n):
    t = templates_list(nowhere, {})["templates"][n]
    broken = tried(nowhere, t["rule"], t["before"], {**t["before"], **t["bad"]})
    assert broken["violations"] and broken["outcome"] in ("findings", "trial")
    assert tried(nowhere, t["rule"], t["before"], {**t["before"], **t["good"]})["outcome"] == "passed"


def test_the_examples_and_templates_are_the_ones_of_the_library(nowhere):
    examples = examples_list(nowhere, {})["examples"]
    assert [e["id"] for e in examples][:3] == ["use-clock", "no-breakpoints", "no-console-log"] and len({e["id"] for e in examples}) == len(examples)
    listed = {t["id"]: t for t in templates_list(nowhere, {})["templates"]}
    assert list(listed) == [t.id for t in TEMPLATES]
    assert all(e["rule"] == listed[e["id"]]["rule"] for e in examples if e["id"] in listed)
    clock = listed["use-clock"]["rule"]
    assert clock["literal"] == "datetime.now()" and clock["pattern"] == literal_pattern("datetime.now()")
    assert listed["no-console-log"]["rule"]["literal"] == ""  # a pattern someone wrote


def test_what_the_example_about_casts_says_it_misses_is_true(nowhere):
    [example] = [e for e in examples_list(nowhere, {})["examples"] if e["id"] == "no-any-cast"]
    lines = ["const a = <any>order;", "const b: any = order;", "const c = order as unknown as Order;", "// never use as any here", "const d = order as  any;"]
    seen = tried(nowhere, example["rule"], {}, {"src/a.ts": "\n".join(lines) + "\n"})
    assert [v["line"] for v in seen["violations"]] == [4, 5]
    assert all(text in example["limits"] for text in ("<any>order", "order: any", "as unknown as Order", "comment"))


def test_templates_are_suggested_on_evidence_only(repo):
    listed = {t["id"]: t for t in templates_list(repo, {})["templates"]}
    assert listed["use-clock"]["matches"] == 3 and listed["use-clock"]["suggested"] == "3 files here match app/**/*.py."
    assert listed["no-console-log"]["matches"] == 0 and listed["no-console-log"]["suggested"] == ""
    commit(repo.root, "Models", {"app/billing/models.py": "x = 1\n", "src/a.py": "x = 1\n", "CHANGELOG.md": "# Changelog\n"}, 1_800_000_000)
    listed = {t["id"]: t for t in templates_list(repo, {})["templates"]}
    assert listed["new-field-needs-migration"]["suggested"] == "1 file here matches **/models.py, but none matches **/migrations/** yet."
    assert listed["changelog-entry"]["suggested"] == "1 file here matches src/**, and 1 file matches CHANGELOG.md."
    assert "detect" not in json.dumps(listed) and "Django" not in listed["new-field-needs-migration"]["suggested"]


def test_a_template_that_is_here_already_is_named(repo):
    assert {t["in_project"] for t in templates_list(repo, {})["templates"]} == {""}
    write(repo.root, ".context/rules/use-clock.md", "---\nid: use-clock\n---\nMine, and only guidance.\n")
    write(repo.root, ".context/rules/debug.md", "---\nid: debug\npaths: ['**/*.py']\nenforce:\n  kind: grep\n"
          "  pattern: '\\bbreakpoint\\(\\)|\\bpdb\\.set_trace\\(\\)|^\\s*import pdb\\b'\n---\nx\n")
    listed = {t["id"]: t["in_project"] for t in templates_list(repo, {})["templates"]}
    assert listed["use-clock"] == "use-clock" and listed["no-breakpoints"] == "debug" and listed["no-print"] == ""


# --- what a test says ---


def test_it_says_of_every_match_what_became_of_it(nowhere):
    seen = tried(nowhere, NOW, {
        "app/edited.py": "a = now()\n", "app/from.py": "moved = now() + a_long_enough_line\n", "app/to.py": "x = 1\n", "app/same.py": "b = now()\n",
        "docs/guide.md": "x\n",
    }, {
        "app/edited.py": "a = now() + 1\n", "app/from.py": "", "app/to.py": "x = 1\nmoved = now() + a_long_enough_line\n", "app/same.py": "b = now()\n",
        "docs/guide.md": "x\ncall now()\n", "app/new.py": "\n".join(["c = now()"] * 7) + "\n", "app/long.py": "now()" + "x" * 500 + "\n",
        ".gitignore": "*.log\n", "app/a.log": "now()\n",
    })
    reasons = said(seen)
    assert reasons["app/edited.py", 1] == (False, "was there before the line was edited")
    assert reasons["app/to.py", 2] == (False, "moved, not new")
    assert reasons["app/same.py", 1] == (False, "was there before")
    assert reasons["docs/guide.md", 2] == (False, "the file is not one the rule is about")
    assert reasons["app/a.log", 1] == (False, "Git ignores the file")
    assert all(reasons["app/new.py", n] == (True, "a new line") for n in range(1, 8))  # also those that a finding only counts
    assert len([v for v in seen["violations"] if v["file"] == "app/new.py"]) == 5 and "2 more new lines" in json.dumps(seen["violations"])
    [long] = [m["text"] for m in seen["matches"] if m["file"] == "app/long.py"]
    assert len(long) == 200 and long.endswith("...")
    assert seen["outcome"] == "findings" and seen["would_block"] is True and "problems to fix" in seen["summary"]
    assert seen["new_lines"]["docs/guide.md"] == [2] and seen["new_lines"]["app/new.py"] == list(range(1, 8)) and "app/same.py" not in seen["new_lines"]


def test_a_file_that_moves_to_where_the_rule_applies(nowhere):
    text = "a = now()\n" + "".join(f"line {n}\n" for n in range(20))
    seen = tried(nowhere, NOW, {"lib/a.py": text}, {"app/a.py": text})
    assert [(v["file"], v["line"]) for v in seen["violations"]] == [("app/a.py", 1)]
    assert "moved to where the rule applies" in said(seen)["app/a.py", 1][1]


def test_a_rule_about_another_file(nowhere):
    rule = {"kind": "change", "pattern": "Field", "require": ["migrations/**"], "paths": ["app/models.py"], "message": "Add it.", "why": "Or it breaks."}
    before, change = {"app/models.py": "a = Field()\n"}, {"app/models.py": "a = Field()\nb = Field()\n"}
    seen = tried(nowhere, rule, before, change)
    assert seen["outcome"] == "trial" and not seen["would_block"]  # on trial unless the form says otherwise
    assert said(seen) == {("app/models.py", 1): (False, "was there before"), ("app/models.py", 2): (True, "a new line, without a change to migrations/**")}
    assert seen["warnings"] == ["require 'migrations/**' matches no files yet"]
    seen = tried(nowhere, rule, before, {**change, "migrations/1.py": "x\n"})
    assert seen["outcome"] == "passed" and said(seen)["app/models.py", 2] == (False, "a change to migrations/** goes with it")


def test_what_is_not_checked_is_never_a_pass(nowhere):
    assert tried(nowhere, {"kind": "guidance", "why": "w", "text": "Be kind."}, {}, {"a.py": "now()\n"})["outcome"] == "no_rules"
    assert tried(nowhere, NOW, {"app/a.py": "now()\n"}, {"app/a.py": "now()\n"})["outcome"] == "no_changes"
    seen = tried(nowhere, NOW, {}, {"lib/a.py": "now()\n"})
    assert seen["outcome"] == "not_applicable" and seen["warnings"] == ["path 'app/**' matches no files"]
    assert "Nothing was checked" in seen["summary"] and not seen["would_block"]
    assert tried(nowhere, NOW, {}, {})["outcome"] == "no_changes"


def test_a_file_that_is_left_out_is_deleted(nowhere):
    seen = tried(nowhere, NOW, {"app/a/b.py": "x = 1\n", "app/c.py": "y = 2\n"}, {"app/a": "z = now()\n", "app/c.py": "y = 2\n"})
    assert list(seen["new_lines"]) == ["app/a"] and [v["file"] for v in seen["violations"]] == ["app/a"]


def test_a_long_list_of_matches_is_cut_and_says_so(nowhere):
    seen = tried(nowhere, NOW, {}, {"app/a.py": "now()\n" * 600})
    assert len(seen["matches"]) == 500 and "matches 600 lines" in seen["warnings"][-1]


# --- what is refused ---


@pytest.mark.parametrize("path", [
    "../out.py", "app/../../out.py", "/etc/x", "C:/x.py", "c:x.py", "a\\b.py", "", " ", "a//b", "./a.py", "a/", ".git/hooks/pre-commit", "sub/.git/config",
    ".GIT/config", "GIT~1/config", ".git./config", ".git /config", ".context/rules/x.md", ".Tiffinai/index.db", "nul", "app/CON.txt", "com1.py", "lpt9", "a.py:stream",
    "a\x00b", "a\nb", "\u202ecod.py", ".g\u200cit/config", "a?.py", "a~1.txt", "app/x.", "app/ x", "x" * 201,
])
def test_a_path_that_could_leave_the_project_is_refused(nowhere, path):
    for asked in ({"before": {path: "x\n"}}, {"after": {path: "x\n"}}):
        answer = playground_test(nowhere, {"rule": NOW, **asked})
        assert answer["ok"] is False and answer["field"] == "files" and answer["error"], path


@pytest.mark.parametrize("asked, word, field", [
    ({"after": {f"{n}.py": "x" for n in range(21)}}, "At most 20 files", "files"),
    ({"before": {"a": "x" * 100_000}, "after": {"a": "x" * 100_000}}, "200,000", "files"),
    ({"after": {"a": "x", "a/b": "y"}}, "both a file and a folder", "files"),
    ({"before": {"App/x.py": "x"}, "after": {"app/x.py": "x"}}, "only in capitals", "files"),
    ({"after": {"a.py": "\ud800"}}, "UTF-8", "files"),
    ({"after": {"a.py": 1}}, "as texts", "files"), ({"after": ["a.py"]}, "as texts", "files"),
    ({"rule": "x"}, "Give the rule", ""),
    ({"rule": {"kind": "script", "cmd": "calc"}}, "runs no commands", "kind"), ({"rule": {"kind": "lint"}}, "runs no commands", "kind"),
    ({"rule": {**NOW, "command": "calc"}}, "runs no commands", "kind"),
])
def test_what_cannot_be_tried_is_refused_before_anything_is_written(nowhere, monkeypatch, asked, word, field):
    monkeypatch.setattr(playground, "_in_its_own_process", lambda *_: pytest.fail("it ran"))
    answer = playground_test(nowhere, {"rule": NOW, **asked})
    assert answer["ok"] is False and word in answer["error"] and answer["field"] == field


@pytest.mark.parametrize("change, word, field", [
    ({"literal": "", "pattern": "("}, "not a valid regular expression", "pattern"), ({"literal": "", "pattern": "x*"}, "matches an empty line", "pattern"),
    ({"why": ""}, "Say why", "why"), ({"paths": ["../x"]}, "not inside the project", "paths"), ({"id": "../x"}, "can't be a rule id", "id"),
    ({"id": "nul"}, "on Windows", "id"),
])
def test_a_rule_that_cannot_work_says_what_is_wrong_and_where(nowhere, change, word, field):
    answer = playground_test(nowhere, {"rule": {**NOW, **change}, "after": {"app/a.py": "now()\n"}})
    assert answer["ok"] is False and word in answer["error"] and answer["field"] == field


SLOW = {"rule": {**NOW, "literal": "", "pattern": "(a+)+$"}, "after": {"app/a.py": "a" * 60 + "!\n"}}


def test_a_pattern_that_takes_for_ever_is_stopped(nowhere):
    assert playground.SECONDS == 10
    answer = playground_test(nowhere, SLOW, seconds=1)  # and `folders` checks that its folder is gone
    assert answer["ok"] is False and answer["field"] == "pattern"
    assert "after 1 second:" in answer["error"] and "takes too long on this text" in answer["error"]


@pytest.mark.slow
def test_it_is_ended_from_outside_when_it_does_not_end_itself(nowhere, monkeypatch):
    never = "import faulthandler as f; f.dump_traceback_later = lambda *_, **__: None; "
    monkeypatch.setattr(playground, "_START", never + playground._START)
    started = time.perf_counter()
    answer = playground_test(nowhere, SLOW, seconds=1)
    assert answer["ok"] is False and answer["field"] == "pattern" and time.perf_counter() - started < playground.START_SECONDS + 15


def test_what_a_test_that_was_cut_off_left_is_removed_later(nowhere, folders):
    old, recent, other = folders / "tiffinai-playground-old", folders / "tiffinai-playground-recent", folders / "something-else"
    for folder in (old, recent, other):
        write(folder, "project/.git/x", "x")
    (old / "project/.git/x").chmod(0o444)  # as Git leaves its files
    for folder in (old, other):
        os.utime(folder, (time.time() - 3600,) * 2)
    assert tried(nowhere, NOW, {}, {"app/a.py": "now()\n"})["outcome"] == "findings"
    assert sorted(p.name for p in folders.iterdir()) == ["something-else", "tiffinai-playground-recent"]  # it may be running
    for folder in (recent, other):
        shutil.rmtree(folder)


def test_a_computer_that_is_too_slow_is_not_blamed_on_the_pattern(nowhere, monkeypatch):
    monkeypatch.setattr(playground, "START_SECONDS", 0.01)
    answer = playground_test(nowhere, {"rule": NOW, "after": {"app/a.py": "now()\n"}}, seconds=0.01)
    assert answer["ok"] is False and answer["field"] == "" and "nothing was checked" in answer["error"]


def test_without_git_or_python_it_says_so(nowhere, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(playground.sys, "executable", str(nowhere.root / "nowhere.exe"))
        assert "could not start" in playground_test(nowhere, {"rule": NOW})["error"]
    with monkeypatch.context() as m:
        m.setattr(playground, "_START", "import sys; sys.stderr.write('no such module\\n'); sys.exit(1)")
        assert "before it had an answer: no such module" in playground_test(nowhere, {"rule": NOW})["error"]
    monkeypatch.setattr(playground.shutil, "which", lambda _name: None)
    assert "needs Git" in playground_test(nowhere, {"rule": NOW})["error"]


# --- nothing of yours ---


def test_nothing_of_yours_is_used_or_changed(repo, monkeypatch, own_home, tmp_path):
    """Not your project, your git settings or ignored files, nor what the program that started it passed along."""
    write(own_home, ".config/git/ignore", "*.py\n")
    hooks = tmp_path / "hooks"
    write(hooks, "pre-commit", "#!/bin/sh\nexit 1\n")
    (hooks / "pre-commit").chmod(0o755)
    config = tmp_path / "gitconfig"
    config.write_text(f"[commit]\n\tgpgsign = true\n[gpg]\n\tprogram = no-such-gpg\n[core]\n\thooksPath = {hooks.as_posix()}\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_DIR", str(repo.root / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(repo.root))
    monkeypatch.setenv("GIT_INDEX_FILE", str(repo.root / ".git/index"))
    monkeypatch.chdir(repo.root)
    before = [{p: p.read_bytes() for p in folder.rglob("*") if p.is_file()} for folder in (repo.root, own_home, tmp_path)]
    # Files with the names of modules must not be taken for them.
    seen = tried(repo, NOW, {"json.py": "raise SystemExit(3)\n", "tiffinai/__init__.py": "raise SystemExit(3)\n"}, {
        "json.py": "raise SystemExit(4)\n", "tiffinai/__init__.py": "", "app/a.py": "now()\n", "re.py": "raise SystemExit(5)\n",
    })
    assert [(v["file"], v["line"]) for v in seen["violations"]] == [("app/a.py", 1)]
    assert [{p: p.read_bytes() for p in folder.rglob("*") if p.is_file()} for folder in (repo.root, own_home, tmp_path)] == before


def test_the_environment_keeps_no_git_settings(monkeypatch, tmp_path):
    for name in ("GIT_DIR", "GIT_ASKPASS", "GIT_CONFIG_PARAMETERS", "git_trace"):
        monkeypatch.setenv(name, "x")
    env = playground._environment(tmp_path)
    assert {k for k in env if k.upper().startswith("GIT_") and k != "GIT_EXEC_PATH"} == {
        "GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM", "GIT_TERMINAL_PROMPT", "GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0",
    }
    assert env.get("PATH") == os.environ.get("PATH")


def test_the_engine_answers_them(nowhere):
    out = io.StringIO()
    engine = Engine(nowhere, out, io.StringIO())
    asked = {"rule": NOW, "before": {}, "after": {"app/a.py": "now()\n"}}
    for n, (method, params) in enumerate((("initialize", {}), ("templates/list", {}), ("playground/examples", {}), ("playground/test", asked))):
        engine.handle(json.dumps({"jsonrpc": "2.0", "id": n, "method": method, "params": params}))
    answers = [json.loads(line)["result"] for line in out.getvalue().splitlines()]
    assert len(answers[1]["templates"]) == len(TEMPLATES) and len(answers[2]["examples"]) == 6
    assert answers[3]["outcome"] == "findings" and re.search(r"1 problem to fix", answers[3]["summary"])
