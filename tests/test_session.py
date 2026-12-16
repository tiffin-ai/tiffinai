import io
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from typer.testing import CliRunner

from tiffinai.chunk import Chunk
from tiffinai.cli import app
from tiffinai.evaluate import score_map
from tiffinai.history import learn, task_map
from tiffinai.hooks import file_hook, prompt_hook
from tiffinai.index import Index
from tiffinai.install import install_claude_hooks
from tiffinai.route import rules_for_file
from tiffinai.session import Sent, edited_files, record_edit
from tiffinai.settings import set_map_with_prompts

from .conftest import write

runner = CliRunner()
VAGUE = "please tidy up the formatting here"  # shares no words with any commit or file

AUTH_RULE = """---
id: auth-sessions
description: How sessions work
paths: ["app/auth/**"]
---
Sessions expire after 30 minutes.
"""


def test_record_edit_keeps_project_files_once(repo, tmp_path):
    assert record_edit(repo, "s1", str(repo.root / "app/auth/login.py"))
    assert record_edit(repo, "s1", "app/auth/session.py")
    assert record_edit(repo, "s1", str(repo.root / "app/auth/login.py"))  # again: moves to the end
    assert not record_edit(repo, "s1", str(tmp_path / "elsewhere.py"))  # outside the project
    assert not record_edit(repo, "s1", str(repo.root / ".context/core.md"))
    assert not record_edit(repo, None, "app/auth/login.py")  # no session id
    assert edited_files(repo, "s1") == ["app/auth/session.py", "app/auth/login.py"]
    assert edited_files(repo, "other") == [] and edited_files(repo, "../../etc") == []


def test_old_sessions_are_removed(repo):
    record_edit(repo, "old", "app/auth/login.py")
    old = repo.cache_dir / "sessions" / "old.json"
    week_ago = time.time() - 8 * 86400
    os.utime(old, (week_ago, week_ago))
    record_edit(repo, "new", "app/auth/login.py")
    assert not old.exists() and edited_files(repo, "new") == ["app/auth/login.py"]


def test_map_follows_the_files_being_edited(repo):
    with Index(repo.db_path) as index:
        learn(repo, index)
        assert task_map(repo, index, VAGUE) == []  # the task text alone finds nothing
        entries = task_map(repo, index, VAGUE, edited=["app/auth/session.py"])
    # login.py shared 3 commits with session.py; README.md shared 1 (the first commit).
    assert [e.path for e in entries] == ["app/auth/login.py", "README.md"]
    assert entries[0].reasons[0] == "changed alongside `app/auth/session.py`, which you edited (3 times)"
    assert entries[1].reasons[0] == "changed alongside `app/auth/session.py`, which you edited (1 time)"


def test_hooks_carry_edits_into_the_next_prompt(repo, monkeypatch):
    monkeypatch.chdir(repo.root)
    write(repo.root, ".context/rules/auth.md", AUTH_RULE)
    assert runner.invoke(app, ["init"]).exit_code == 0

    assert runner.invoke(app, ["settings", "map", "on"]).exit_code == 0
    edit = {"session_id": "s1", "cwd": str(repo.root), "tool_input": {"file_path": str(repo.root / "app/auth/session.py")}}
    told = io.StringIO()
    assert file_hook(io.StringIO(json.dumps(edit)), io.StringIO(), told) == 0
    assert edited_files(repo, "s1") == ["app/auth/session.py"]
    assert "Sessions expire after 30 minutes." in told.getvalue()  # the rule for that file comes right away...

    def context(session_id):
        out = io.StringIO()
        prompt_hook(io.StringIO(json.dumps({"prompt": VAGUE, "cwd": str(repo.root), "session_id": session_id})), out)
        return json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"] if out.getvalue() else ""

    text = context("s1")
    assert "`app/auth/login.py`" in text and "which you edited" in text
    assert "- `app/auth/session.py`" not in text  # the agent already has it
    assert "Sessions expire after 30 minutes." not in text  # ...and isn't repeated
    assert "which you edited" not in context("someone-else")


@pytest.fixture
def talk(repo, monkeypatch):
    """Send events to the hooks, as Claude Code would in one session, and get what Claude would be told."""
    monkeypatch.chdir(repo.root)
    write(repo.root, ".context/rules/auth.md", AUTH_RULE)
    write(repo.root, ".context/rules/python.md", "---\nid: python\npaths: [\"**/*.py\"]\n---\nUse type hints.\n")
    write(repo.root, ".context/core.md", "# Project core\nPython 3.12. Run the tests with pytest -q.\n")  # filled in: the template isn't sent
    assert runner.invoke(app, ["init"]).exit_code == 0

    def send(prompt=None, read=None, edit=None, **event):
        out, err = io.StringIO(), io.StringIO()
        event = {"session_id": "s1", "cwd": str(repo.root), **event}
        if prompt:
            assert prompt_hook(io.StringIO(json.dumps({**event, "prompt": prompt})), out) == 0
        else:
            event |= {"tool_name": "Read" if read else "Edit", "tool_input": {"file_path": str(repo.root / (read or edit))}}
            if edit and (repo.root / edit).exists():
                event["tool_input"]["content"] = (repo.root / edit).read_text(encoding="utf-8")
            if file_hook(io.StringIO(json.dumps(event)), err, out) == 2:
                return err.getvalue()
        return json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"] if out.getvalue() else ""

    return send


def test_rules_come_when_a_file_they_cover_is_opened(repo, talk):
    first = talk(prompt="fix the session timeout in login")
    assert "Project core" in first and "Use type hints" not in first  # no file open yet
    opened = talk(read="app/auth/login.py")
    assert "Sessions expire" in opened and opened.index("auth-sessions") < opened.index("[python]")  # the closer rule first
    assert edited_files(repo, "s1") == []  # reading isn't editing
    assert talk(read="app/auth/session.py") == talk(edit="app/auth/session.py") == ""  # already told
    assert talk(read="docs/guide.md") == ""
    assert talk(prompt="fix the session timeout in login") == ""  # all of it was sent
    set_map_with_prompts(repo, True)
    again = talk(prompt="fix the session timeout in login")
    assert "Files most likely" in again and "Project core" not in again  # the map is for this prompt; the rest was sent

    assert "Use type hints" in talk(read="app/auth/login.py", agent_id="helper")  # a subagent hasn't seen any of it
    assert "Project core" in talk(prompt="fix the session timeout in login", session_id="s2")


def test_a_changed_rule_is_sent_again(repo, talk):
    assert "Use type hints." in talk(read="app/auth/login.py")
    write(repo.root, ".context/rules/python.md", "---\nid: python\npaths: [\"**/*.py\"]\n---\nUse type hints everywhere.\n")
    assert runner.invoke(app, ["build"]).exit_code == 0
    assert "Use type hints everywhere." in talk(read="app/auth/login.py")


def test_everything_is_sent_again_after_compaction(tmp_path, talk):
    transcript = tmp_path / "t.jsonl"
    log = {"transcript_path": str(transcript)}
    transcript.write_text('{"type":"user"}\n')
    assert "Use type hints" in talk(read="app/auth/login.py", **log)
    with transcript.open("a") as fh:  # someone talking about compaction is not compaction
        fh.write(json.dumps({"type": "user", "message": {"content": '"subtype":"compact_boundary"'}}) + "\n")
    assert talk(read="app/auth/login.py", **log) == ""
    with transcript.open("a") as fh:
        fh.write('{"type":"system","subtype":"compact_boundary"}\n')
    assert "Use type hints" in talk(read="app/auth/login.py", **log)
    assert talk(read="app/auth/login.py", **log) == ""  # once


def test_rules_still_come_along_with_a_violation(repo, talk):
    write(repo.root, ".context/rules/no-print.md", "---\nid: no-print\nenforce: {kind: grep, pattern: 'print'}\n---\nNo print.\n")
    assert runner.invoke(app, ["build"]).exit_code == 0
    write(repo.root, "app/auth/login.py", "print(1)\n")
    assert talk(read="app/auth/login.py", session_id="reader").count("no-print") == 0  # reading breaks no rule
    said = talk(edit="app/auth/login.py")
    assert "app/auth/login.py:1: [no-print]" in said and "Use type hints" in said


def test_one_file_sends_a_limited_amount(repo):
    rules = [Chunk(f"r{n}", "word " * 900, "x", paths=["**/*.py"], priority="must" if n == 2 else "should") for n in range(3)]
    assert [c.id for c in rules_for_file(rules, "a.py")] == ["r2", "r0", "r1"]
    assert rules_for_file(rules, "a.md") == []


def test_files_opened_side_by_side_get_each_rule_once(repo):
    def send(_):
        sent = Sent(repo, "s1")
        try:
            if won := sent.claim("rule", "text"):
                sent.confirm()
            return won
        finally:
            sent.close()

    with ThreadPoolExecutor(16) as pool:  # Claude Code runs a hook for each, at the same time
        won = list(pool.map(send, range(64)))
    assert won.count(True) == 1
    assert Sent(repo, None).claim("rule", "text") and Sent(repo, None).claim("rule", "text")  # no session to remember


def test_init_updates_the_hook_an_older_version_installed(repo):
    settings = repo.root / ".claude" / "settings.json"
    old = {"matcher": "Edit|Write|MultiEdit", "hooks": [{"type": "command", "command": "tiffinai hook post-edit", "timeout": 30}]}
    write(repo.root, ".claude/settings.json", json.dumps({"hooks": {"PostToolUse": [old]}}))
    assert install_claude_hooks(repo) and not install_claude_hooks(repo)
    assert [e["matcher"] for e in json.loads(settings.read_text())["hooks"]["PostToolUse"]] == ["Read|Edit|Write|MultiEdit"]
    old["matcher"] = "Write"  # chosen by the user
    write(repo.root, ".claude/settings.json", json.dumps({"hooks": {"PostToolUse": [old]}}))
    install_claude_hooks(repo)
    assert json.loads(settings.read_text())["hooks"]["PostToolUse"][0]["matcher"] == "Write"


def test_eval_scores_the_map_after_a_first_edit(repo):
    with Index(repo.db_path) as index:
        learn(repo, index)
        score = score_map(repo, index)
    assert len(score.multi_file) == 2  # both scored changes edited login.py and session.py
    assert score.after_first == 1.0  # given one, the map always lists the other
    data = json.loads(score.to_json())["summary"]
    assert data["multi_file_cases"] == 2 and data["after_first"] == 1.0
    assert "After the agent has edited one of the files" in score.render()
