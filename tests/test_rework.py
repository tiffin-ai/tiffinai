"""`tiffinai rework`: each number against a story worked out by hand, and what is never kept."""

import io
import json
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tiffinai import rework
from tiffinai.approval import Approvals
from tiffinai.chunk import load_chunks
from tiffinai.cli import app
from tiffinai.compile import build_rules
from tiffinai.hooks import file_hook
from tiffinai.project import Project
from tiffinai.settings import own_file, set_counting

from .conftest import commit, git, write

runner = CliRunner()
FILE = "app/auth/login.py"
GOOD, BAD = "def f():\n    return 1\n", "def f():\n    old_login(1)\n    return 1\n"


def rule(repo, name, pattern="old_login\\(", mode="block", extra="", paths='["app/**"]'):
    write(repo.root, f".context/rules/{name}.md", f"---\nid: {name}\npaths: {paths}\nenforce: {{kind: grep, pattern: '{pattern}', mode: {mode}}}\n{extra}---\nx\n")
    assert not build_rules(repo).errors


def edit(repo, text, file=FILE, prompt="p1", session="s1", patch=None, **event):
    """The agent saves a file. Returns the hook's exit code. ``patch``: the lines Claude Code says it changed."""
    if text is not None:
        write(repo.root, file, text)
    tool_input = {"file_path": str(repo.root / file)}
    if patch is None and (repo.root / file).exists():  # what the agent wrote: here, all of the file
        tool_input["content"] = (repo.root / file).read_text(encoding="utf-8")
    event = {"tool_name": "Edit", "tool_input": tool_input, "cwd": str(repo.root), "session_id": session, **event}
    if prompt:
        event["prompt_id"] = prompt
    if patch is not None:
        event["tool_response"] = {"structuredPatch": [{"oldStart": 1, "lines": patch}]}
    return file_hook(io.StringIO(json.dumps(event)), io.StringIO(), io.StringIO())


def numbers(repo, rule="no-old-login", mode="block", agent="main", **wanted):
    """The numbers asked for, next to the ones there are."""
    rows = [r for r in rework.load(repo).per_rule(mode) if r["rule"] == rule and r["agent"] == agent]
    return {k: rows[0][k] if rows else 0 for k in wanted}


@pytest.fixture
def ruled(repo):
    rule(repo, "no-old-login")
    return repo


# --- edits and first attempts ---------------------------------------------------------------------------


def test_right_straight_away(ruled):
    assert edit(ruled, GOOD) == 0
    want = dict(edits=1, checked=1, first=1, passed=1, unchecked=0, problems=0, requests=0)
    assert numbers(ruled, **want) == want


def test_a_problem_that_stays_is_counted_once_and_then_fixed(ruled):
    assert edit(ruled, BAD) == 2
    assert edit(ruled, "# a comment\n" + BAD) == 2  # still there, one line down
    assert edit(ruled, BAD.replace("old_login(1)", "old_login(2)")) == 2  # still there, on a line that was edited
    want = dict(edits=3, checked=3, first=1, passed=0, problems=1, same_request=0, no_fix_seen=1, requests=1)
    assert numbers(ruled, **want) == want  # following up on a problem is no first attempt
    assert edit(ruled, GOOD) == 0
    want = dict(edits=4, first=1, passed=0, problems=1, same_request=1, later=0, no_fix_seen=0)
    assert numbers(ruled, **want) == want
    assert edit(ruled, GOOD + "\n") == 0
    want = dict(edits=5, first=2, passed=1, problems=1)
    assert numbers(ruled, **want) == want


def test_undoing_the_edit_is_a_fix_too(ruled):
    """The file is then as it was committed, so no rule has anything to look at."""
    before = (ruled.root / FILE).read_text()
    assert edit(ruled, before + "old_login(1)\n") == 2
    assert edit(ruled, before) == 0
    want = dict(edits=1, problems=1, same_request=1, no_fix_seen=0)
    assert numbers(ruled, **want) == want


def test_several_of_the_same_kind(ruled):
    edit(ruled, "old_login(1)\n" * 8)  # more than the five the agent is shown
    want = dict(problems=8, requests=1)
    assert numbers(ruled, **want) == want
    edit(ruled, "old_login(1)\n" * 3)
    want = dict(problems=8, same_request=5, no_fix_seen=3)
    assert numbers(ruled, **want) == want


def test_fixed_in_a_later_request_or_session(ruled):
    edit(ruled, BAD, prompt="p1")
    edit(ruled, BAD + "\n", prompt="p2", session="s2")  # another session finds it still there: not a new one
    edit(ruled, GOOD, prompt="p2", session="s2")
    want = dict(problems=1, same_request=0, later=1, no_fix_seen=0, requests=1)
    assert numbers(ruled, **want) == want


def test_without_the_prompts_id_a_fix_is_never_called_the_same_request(ruled):
    edit(ruled, BAD, prompt="")
    edit(ruled, GOOD, prompt="")
    want = dict(problems=1, same_request=0, later=1)
    assert numbers(ruled, **want) == want


def test_committing_a_problem_is_not_fixing_it(ruled):
    edit(ruled, BAD)
    git(ruled.root, "add", "-A")
    git(ruled.root, "commit", "-q", "-m", "Commit it anyway")
    assert edit(ruled, BAD + "\n") == 0
    want = dict(problems=1, same_request=0, later=0, no_fix_seen=1)
    assert numbers(ruled, **want) == want


def test_what_was_in_the_file_already_is_not_the_agents(ruled):
    write(ruled.root, FILE, BAD)  # you were working on it, and have not committed it
    assert edit(ruled, BAD + "x = 1\n", patch=["     return 1", "+x = 1"]) == 0  # nor does the hook ask the agent to fix it
    want = dict(edits=1, first=1, passed=1, problems=0)
    assert numbers(ruled, **want) == want
    edit(ruled, BAD + "old_login(2)\n", patch=["-x = 1", "+old_login(2)"])
    want = dict(problems=1)
    assert numbers(ruled, **want) == want


# --- whose it was ---------------------------------------------------------------------------------------


def test_rules_on_trial_are_kept_apart(ruled):
    rule(ruled, "no-todo", "TODO", "trial")
    assert edit(ruled, "x = 1  # TODO\n") == 0
    report = rework.load(ruled)
    assert report.total("block") | {"problems": 0, "passed": 1, "edits": 1} == report.total("block")
    assert report.total("trial") | {"problems": 1, "passed": 0, "edits": 1} == report.total("trial")
    text = report.render()
    assert text.index("Rules that block") < text.index("no-old-login, main") < text.index("Rules on trial") < text.index("no-todo, main")


def test_an_edit_counts_once_however_many_rules_are_about_it(ruled):
    rule(ruled, "no-print", "print\\(")
    edit(ruled, "old_login(1)\nprint(1)\n")
    total = rework.load(ruled).total("block")
    assert (total["edits"], total["first"], total["passed"], total["problems"]) == (1, 1, 0, 2)


def test_what_recurs_by_rule_and_agent(ruled):
    helper = {"agent_id": "h1", "agent_type": "general-purpose"}
    for n, who in enumerate(({}, {}, helper)):
        edit(ruled, BAD, f"app/new{n}.py", prompt=f"p{n}", **who)
    edit(ruled, BAD, "app/new9.py", prompt="p1")  # twice in one request is not twice as bad
    want = dict(problems=3, requests=2)
    assert numbers(ruled, **want) == want
    want = dict(problems=1, requests=1)
    assert numbers(ruled, agent="general-purpose", **want) == want
    assert [(r["rule"], r["agent"], r["requests"]) for r in rework.load(ruled).recurring] == [("no-old-login", "main", 2)]
    assert "no-old-login, main: in 2 requests, 3 problems" in rework.load(ruled).render()


def test_a_helpers_problem_fixed_by_another_stays_the_helpers(ruled):
    edit(ruled, BAD, agent_id="h1", agent_type="general-purpose")
    edit(ruled, GOOD)
    want = dict(problems=1, same_request=1)
    assert numbers(ruled, agent="general-purpose", **want) == want
    assert numbers(ruled, problems=0) == {"problems": 0}


# --- not checked ----------------------------------------------------------------------------------------


def command_rule(repo, script, files=""):
    write(repo.root, "lint.py", script)
    write(repo.root, ".context/rules/lint.md", f"---\nid: lint\npaths: ['app/**']\nenforce: {{kind: lint, cmd: '\"{sys.executable}\" lint.py{files}'}}\n---\nx\n")
    assert not build_rules(repo).errors
    return [c for c in load_chunks(repo.context_dir, repo.root)[0] if c.id == "lint"]


def test_a_command_that_may_not_run_is_never_a_pass(repo, monkeypatch):
    for name in ("CI", "GITHUB_ACTIONS"):
        monkeypatch.delenv(name, raising=False)
    chunks = command_rule(repo, "import sys; sys.exit('app/auth/login.py:1: E1 too long (93 > 88)')\n")
    assert edit(repo, "a = 1\n") == 0
    want = dict(edits=1, checked=0, first=0, passed=0, unchecked=1, problems=0)
    assert numbers(repo, "lint", **want) == want
    report = rework.load(repo)
    assert report.total("block")["passed"] == 0 and [r["rule"] for r in report.unchecked] == ["lint"]
    assert "Not checked, and not counted as right" in report.render() and "lint, main: 1 of 1 edits" in report.render()

    Approvals(repo).approve(chunks)
    assert edit(repo, "a = 2\n") == 2
    write(repo.root, "lint.py", "import sys; sys.exit('app/auth/login.py:1: E1 too long (91 > 88)')\n")
    assert edit(repo, "a = 3\n") == 0  # the script changed, so it needs a new yes: nobody looked
    want = dict(checked=1, unchecked=2, problems=1, no_fix_seen=1)
    assert numbers(repo, "lint", **want) == want
    Approvals(repo).approve(chunks)
    assert edit(repo, "a = 4\n") == 2  # the same problem, with another number in its message
    want = dict(checked=2, problems=1, no_fix_seen=1)
    assert numbers(repo, "lint", **want) == want


def test_a_partly_checked_edit_is_not_called_right(ruled):
    command_rule(ruled, "pass\n")  # nobody allowed it
    edit(ruled, GOOD)
    report = rework.load(ruled)
    total = report.total("block")
    assert {k: total[k] for k in ("edits", "checked", "partial", "unchecked", "first", "passed")} == {
        "edits": 1, "checked": 0, "partial": 1, "unchecked": 0, "first": 0, "passed": 0,
    }
    want = dict(edits=1, checked=1, first=1, passed=1, unchecked=0)
    assert numbers(ruled, **want) == want  # the rule that did run keeps its own numbers
    want = dict(edits=1, checked=0, first=0, passed=0, unchecked=1)
    assert numbers(ruled, "lint", **want) == want
    assert "only some rules ran" in report.render()


def test_wholly_partly_and_not_checked_edits_add_up(ruled):
    chunks = command_rule(ruled, "pass\n")
    rule(ruled, "docs-only", "FIXME", paths='["docs/**"]')
    edit(ruled, BAD)  # partly: a problem in it still counts as one
    edit(ruled, "Text\n", "docs/guide.md")  # wholly: only one rule is about it
    write(ruled.root, ".context/rules/no-old-login.md", "---\nid: no-old-login\npaths: ['docs/**']\nenforce: {kind: grep, pattern: 'old_login'}\n---\nx\n")
    assert not build_rules(ruled).errors
    edit(ruled, GOOD, "app/other.py")  # not at all: the only rule about it may not run
    Approvals(ruled).approve(chunks)
    edit(ruled, GOOD, "app/third.py")  # wholly
    total = rework.load(ruled).total("block")
    assert {k: total[k] for k in ("edits", "checked", "partial", "unchecked", "first", "passed", "problems")} == {
        "edits": 4, "checked": 2, "partial": 1, "unchecked": 1, "first": 2, "passed": 2, "problems": 1,
    }


def test_a_command_that_did_not_finish_is_not_checked(repo, monkeypatch):
    chunks = command_rule(repo, "import time; time.sleep(60)\n")
    Approvals(repo).approve(chunks)
    from tiffinai import checks

    monkeypatch.setattr(checks, "check", lambda *args, real=checks.check, **kw: real(*args, **{**kw, "timeout": 1}))
    assert edit(repo, "a = 1\n") == 2  # the agent is told, as before
    want = dict(checked=0, passed=0, unchecked=1, problems=0)
    assert numbers(repo, "lint", **want) == want


def test_a_problem_without_a_place_is_closed_only_when_the_command_is_content(ruled):
    rule(ruled, "docs-only", "FIXME", paths='["docs/**"]')
    chunks = command_rule(ruled, "import os, sys; sys.exit('something is wrong' if os.path.exists('wrong') else 0)\n")
    Approvals(ruled).approve(chunks)
    write(ruled.root, "wrong", "")
    edit(ruled, "a = 1\n")
    edit(ruled, "Text\n", "docs/guide.md")  # the command isn't about this file, so it didn't run
    edit(ruled, "b = 1\n", "app/other.py")
    want = dict(problems=1, no_fix_seen=1)
    assert numbers(ruled, "lint", **want) == want
    (ruled.root / "wrong").unlink()
    edit(ruled, "b = 2\n", "app/other.py")
    want = dict(problems=1, same_request=1)
    assert numbers(ruled, "lint", **want) == want


PER_FILE = "import sys; sys.exit('something is wrong' if 'wrong' in open(sys.argv[1]).read() else 0)\n"  # names no place


def test_a_problem_without_a_place_belongs_to_the_file_the_command_was_given(ruled):
    Approvals(ruled).approve(command_rule(ruled, PER_FILE, files=" {files}"))
    edit(ruled, "wrong = 1\n", "app/a.py")
    edit(ruled, "right = 1\n", "app/b.py")  # passing here says nothing about a.py
    want = dict(edits=2, first=2, passed=1, problems=1, same_request=0, later=0, no_fix_seen=1)
    assert numbers(ruled, "lint", **want) == want
    edit(ruled, "wrong = 2\n", "app/b.py")  # a problem of its own
    want = dict(problems=2, no_fix_seen=2)
    assert numbers(ruled, "lint", **want) == want
    edit(ruled, "right = 1\n", "app/a.py")
    want = dict(problems=2, same_request=1, no_fix_seen=1)
    assert numbers(ruled, "lint", **want) == want


def removed(repo, file):
    """The hook for an edit of a file that is gone by the time it looks."""
    (repo.root / file).unlink()
    return edit(repo, None, file)


@pytest.mark.parametrize("known", [True, False])
def test_deleting_a_file_fixes_nothing(ruled, known):
    """``known``: whether git has the file. One it doesn't know leaves no trace in the diff."""
    Approvals(ruled).approve(command_rule(ruled, PER_FILE, files=" {files}"))
    file = FILE if known else "app/new.py"
    edit(ruled, "old_login(1)\nwrong = 1\n", file)
    before = rework.load(ruled).rows
    assert removed(ruled, file) == 0
    assert rework.load(ruled).rows == before  # neither a fix nor an edit that was right
    edit(ruled, GOOD, "app/other.py")
    for name in ("no-old-login", "lint"):
        want = dict(problems=1, same_request=0, later=0, no_fix_seen=1)
        assert numbers(ruled, name, **want) == want


def test_writing_a_deleted_file_anew_does_not_fix_the_old_one(ruled):
    edit(ruled, BAD, "app/new.py")
    (ruled.root / "app/new.py").unlink()  # by a shell command, which no hook sees
    edit(ruled, GOOD, "app/new.py", tool_name="Write", tool_response={"type": "create", "structuredPatch": []})
    want = dict(problems=1, same_request=0, later=0, no_fix_seen=1)
    assert numbers(ruled, **want) == want


def test_rules_without_a_check_are_named(ruled):
    write(ruled.root, ".context/rules/taste.md", "---\nid: taste\n---\nKeep it clean.\n")
    report = rework.load(ruled, rules=load_chunks(ruled.context_dir, ruled.root)[0])
    assert report.text_only == ["taste"] and "Nothing is known about 1 rule without a check: taste." in report.render()


# --- what is kept, and who decides ----------------------------------------------------------------------


def test_nothing_that_was_written_is_kept(ruled):
    secret = "SECRET_old_login(customer_42)"
    event = {"last_assistant_message": "SECRET answer", "tool_response": {"structuredPatch": [{"lines": [f"+{secret}"]}], "originalFile": "SECRET"}}
    edit(ruled, f"{secret}\n", "app/SECRET_name.py", prompt="SECRET-prompt-id", session="SECRET-session", transcript_path="SECRET/path.jsonl", **event)
    assert numbers(ruled, problems=1) == {"problems": 1}
    raw = rework.db_path(ruled).read_bytes()
    for text in (b"SECRET", b"customer", b"old_login(", b"app/", ruled.root.name.encode() + b"/", b"s1"):
        assert text not in raw, text
    said = json.dumps(rework.stored(ruled))
    assert "SECRET" not in said and "no-old-login" in said
    tables = rework.stored(ruled)["tables"]
    assert set(tables) == {"counts", "open", "broken", "key"}
    assert len(tables["open"]) == 1 and len(tables["open"][0]["problem"]) == 24


def test_hashes_go_with_the_problem_or_after_a_week(ruled):
    edit(ruled, BAD)
    edit(ruled, GOOD)
    assert rework.stored(ruled)["tables"]["open"] == []
    edit(ruled, BAD, "app/a.py")
    with sqlite3.connect(rework.db_path(ruled)) as db:
        db.execute("UPDATE open SET seen = seen - 8 * 86400")
        db.execute("UPDATE broken SET seen = seen - 8 * 86400")
    edit(ruled, GOOD, "app/b.py")
    tables = rework.stored(ruled)["tables"]
    assert tables["open"] == tables["broken"] == []
    assert numbers(ruled, problems=2, no_fix_seen=1) == {"problems": 2, "no_fix_seen": 1}


def test_you_can_turn_it_off_look_at_it_and_delete_it(ruled, monkeypatch):
    monkeypatch.chdir(ruled.root)
    edit(ruled, BAD)
    assert runner.invoke(app, ["settings", "rework", "off"]).exit_code == 0
    edit(ruled, GOOD)
    assert numbers(ruled, edits=1, same_request=0) == {"edits": 1, "same_request": 0}
    shown = runner.invoke(app, ["rework"]).output
    assert "Counting is off" in shown and "no-old-login, main" in shown
    stored = json.loads(runner.invoke(app, ["rework", "--stored"]).output)
    assert stored["tables"]["counts"][0]["edits"] == 1
    assert runner.invoke(app, ["rework", "--delete"], input="n\n").exit_code != 0 and rework.db_path(ruled).exists()
    assert runner.invoke(app, ["rework", "--delete", "--yes"]).exit_code == 0
    assert not rework.db_path(ruled).exists()
    assert "Nothing is kept" in runner.invoke(app, ["rework", "--delete"]).output
    edit(ruled, BAD)
    assert not rework.db_path(ruled).exists()
    set_counting(True)
    edit(ruled, BAD)
    assert rework.db_path(ruled).exists()


def test_a_settings_file_nobody_can_read_means_off(ruled):
    own_file().parent.mkdir(parents=True, exist_ok=True)
    own_file().write_text("{broken", encoding="utf-8")
    edit(ruled, BAD)
    assert not rework.db_path(ruled).exists()


def test_a_project_cannot_turn_it_on_for_you(ruled):
    set_counting(False)
    write(ruled.root, ".context/settings.json", '{"count_rework": true}')
    edit(ruled, BAD)
    assert not rework.db_path(ruled).exists()


def test_files_no_rule_is_about_leave_nothing_behind(ruled):
    edit(ruled, "Text\n", "docs/guide.md")
    assert not rework.db_path(ruled).exists()


def test_the_copies_an_eval_makes_are_not_counted(tmp_path):
    project = Project(tmp_path / "tiffinai-eval-1234" / "copy")
    project.root.mkdir(parents=True)
    rule(project, "no-old-login")
    assert edit(project, BAD) == 2 and not rework.db_path(project).exists()


# --- it never gets in the way ---------------------------------------------------------------------------


def test_counting_problems_never_reach_the_agent(ruled, monkeypatch):
    rework.db_path(ruled).write_bytes(b"this is not a database" * 100)
    assert edit(ruled, BAD) == 2 and edit(ruled, GOOD) == 0
    monkeypatch.setattr(rework, "record", lambda *_args: 1 / 0)
    assert edit(ruled, BAD) == 2


@pytest.mark.parametrize("busy", ["writing", "reading"])
def test_a_busy_database_is_not_waited_for(ruled, monkeypatch, busy):
    """Another hook may be writing when this one starts, or a report reading when it wants to finish."""
    edit(ruled, GOOD)
    took = []

    def timed(*args, real=rework.record):
        start = time.perf_counter()
        try:
            real(*args)
        finally:
            took.append(time.perf_counter() - start)

    monkeypatch.setattr(rework, "record", timed)
    other = sqlite3.connect(rework.db_path(ruled), isolation_level=None)
    other.execute("BEGIN IMMEDIATE" if busy == "writing" else "BEGIN")
    other.execute("SELECT * FROM counts").fetchall()
    assert edit(ruled, BAD) == 2
    other.execute("ROLLBACK")
    other.close()
    assert took[0] < 0.25  # 50 ms of waiting, and room for a slow computer
    assert numbers(ruled, edits=1, problems=0) == {"edits": 1, "problems": 0}
    report = rework.load(ruled)
    assert report.skipped == report.to_dict()["skipped"] == 1
    assert "1 edit was not counted" in report.render()
    edit(ruled, BAD)
    assert numbers(ruled, edits=2, problems=1) == {"edits": 2, "problems": 1}


def test_noting_a_skipped_edit_waits_for_nothing_and_may_fail(ruled, monkeypatch):
    edit(ruled, GOOD)
    rework.skipped_path(ruled).mkdir()  # so it can't be written
    other = sqlite3.connect(rework.db_path(ruled), isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    assert edit(ruled, BAD) == 2
    other.close()
    assert rework.load(ruled).skipped == 0


def test_skipped_edits_are_shown_and_deleted_with_the_rest(ruled, monkeypatch):
    edit(ruled, GOOD)
    long_ago = (date.today() - timedelta(days=40)).isoformat()
    rework.skipped_path(ruled).write_text(f"{long_ago}\n{date.today().isoformat()}\n", encoding="utf-8")
    assert rework.load(ruled).skipped == 2 and rework.load(ruled, since=date.today().isoformat()).skipped == 1
    assert rework.stored(ruled)["skipped"] == [long_ago, date.today().isoformat()]
    rework.db_path(ruled).unlink()  # also when there is nothing else
    monkeypatch.chdir(ruled.root)
    assert runner.invoke(app, ["rework", "--delete", "--yes"]).output.startswith("Deleted.")
    assert not rework.skipped_path(ruled).exists() and not rework.delete(ruled)


def test_edits_side_by_side_are_counted_whole_or_not_at_all(ruled):
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda n: edit(ruled, BAD, f"app/side{n}.py"), range(16)))
    got = numbers(ruled, edits=0, problems=0, requests=0)
    assert codes == [2] * 16  # whatever happens to the numbers
    assert 1 <= got["edits"] == got["problems"] <= 16 and got["requests"] == 1
    assert got["edits"] == 16 or rework.load(ruled).skipped


# --- the command ----------------------------------------------------------------------------------------


def test_the_report_by_days_and_as_json(ruled, monkeypatch):
    monkeypatch.chdir(ruled.root)
    assert "No edits counted" in runner.invoke(app, ["rework"]).output
    edit(ruled, BAD)
    long_ago = (date.today() - timedelta(days=40)).isoformat()
    with sqlite3.connect(rework.db_path(ruled)) as db:
        db.execute("UPDATE counts SET day = ?", (long_ago,))
    edit(ruled, GOOD, "app/other.py")
    data = json.loads(runner.invoke(app, ["rework", "--json"]).output)
    assert data["block"]["total"] == {
        "edits": 1, "checked": 1, "partial": 0, "first": 1, "passed": 1, "unchecked": 0, "problems": 0, "same_request": 0, "later": 0, "no_fix_seen": 0,
    }
    data = json.loads(runner.invoke(app, ["rework", "--json", "--days", "60"]).output)
    assert data["block"]["total"]["problems"] == 1 and data["first_day"] == long_ago
    text = runner.invoke(app, ["rework", "--days", "60"]).output
    assert "These are counts, not savings." in text and "%" not in text  # two edits are too few for a percentage


def test_reading_the_report_writes_nothing(repo, monkeypatch):
    monkeypatch.chdir(repo.root)
    assert runner.invoke(app, ["rework"]).exit_code == 0 and runner.invoke(app, ["rework", "--stored"]).exit_code == 0
    assert not repo.cache_dir.exists() and not Path.home().joinpath(".tiffinai").exists()


import pytest as _pytest  # noqa: E402

pytestmark = _pytest.mark.slow  # many git repos and processes: skipped by `pytest -m "not slow"`
