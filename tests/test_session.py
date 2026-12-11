import io
import json
import os
import time

from typer.testing import CliRunner

from tiffinai.cli import app
from tiffinai.evaluate import score_map
from tiffinai.history import learn, task_map
from tiffinai.hooks import post_edit_hook, prompt_hook
from tiffinai.index import Index
from tiffinai.session import edited_files, record_edit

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

    edit = {"session_id": "s1", "cwd": str(repo.root), "tool_input": {"file_path": str(repo.root / "app/auth/session.py")}}
    assert post_edit_hook(io.StringIO(json.dumps(edit)), io.StringIO()) == 0
    assert edited_files(repo, "s1") == ["app/auth/session.py"]

    def context(session_id):
        out = io.StringIO()
        prompt_hook(io.StringIO(json.dumps({"prompt": VAGUE, "cwd": str(repo.root), "session_id": session_id})), out)
        return json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"] if out.getvalue() else ""

    text = context("s1")
    assert "`app/auth/login.py`" in text and "which you edited" in text
    assert "- `app/auth/session.py`" not in text  # the agent already has it
    assert "Sessions expire after 30 minutes." in text  # the rule for the edited file's path applies
    assert "which you edited" not in context("someone-else")


def test_eval_scores_the_map_after_a_first_edit(repo):
    with Index(repo.db_path) as index:
        learn(repo, index)
        score = score_map(repo, index)
    assert len(score.multi_file) == 2  # both scored changes edited login.py and session.py
    assert score.after_first == 1.0  # given one, the map always lists the other
    data = json.loads(score.to_json())["summary"]
    assert data["multi_file_cases"] == 2 and data["after_first"] == 1.0
    assert "After the agent has edited one of the files" in score.render()
