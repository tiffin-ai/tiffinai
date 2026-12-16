"""`change` rules: when some files change, another one must change too ("models changed, so a migration")."""

import io
import json

import pytest

from typer.testing import CliRunner

from tiffinai.checks import rule_problems
from tiffinai.chunk import Chunk
from tiffinai.cli import app
from tiffinai.compile import build_rules
from tiffinai.contribution import make_plan, run_plan
from tiffinai.hooks import codex_stop_hook, file_hook, prompt_hook, stop_hook
from tiffinai.install import install_claude_hooks
from tiffinai.replay import find_rule, replay

from .conftest import commit, git, write

MIGRATION = """---
id: model-needs-migration
paths: ["app/models/**"]
why: A model change without a migration breaks the next deploy.
enforce:
  kind: change
  require: ["app/migrations/**"]
  message: Changed a model? Add a migration in app/migrations/.
---
When you change a model, add its migration in the same pull request.
"""

NOTES = """---
id: api-needs-release-note
paths: ["app/api/**"]
enforce:
  kind: change
  require: "docs/releases/*.md"
  pattern: '^def [a-z]'
---
A new public function in the API needs a release note.
"""


def project_with_rules(repo):
    commit(repo.root, "Add models and rules", {
        ".context/rules/model-needs-migration.md": MIGRATION,
        ".context/rules/api-needs-release-note.md": NOTES,
        "app/models/user.py": "class User:\n    name = 1\n",
        "app/migrations/0001_initial.py": "# initial\n",
        "app/api/views.py": "def _helper():\n    return 1\n",
        "docs/releases/6.0.md": "# 6.0\n",
    }, 1_701_000_000)
    return repo


def found(project, **kw):
    report = run_plan(make_plan(project, base="HEAD", **kw), lambda c: False)
    return [(v.rule_id, v.file, v.line) for v in report.result.violations], report


def test_a_change_without_its_companion_is_flagged_where_it_happened(repo):
    project = project_with_rules(repo)
    write(project.root, "app/models/user.py", "class User:\n    name = 1\n    email = 2\n")
    got, report = found(project)
    assert got == [("model-needs-migration", "app/models/user.py", 3)]
    assert report.result.violations[0].message == "Changed a model? Add a migration in app/migrations/."

    write(project.root, "app/migrations/0002_email.py", "# add email\n")
    assert found(project)[0] == []


def test_a_pattern_narrows_when_the_rule_applies(repo):
    project = project_with_rules(repo)
    write(project.root, "app/api/views.py", "def _helper():\n    return 2\n")  # private: no release note needed
    assert found(project)[0] == []
    write(project.root, "app/api/views.py", "def _helper():\n    return 2\n\n\ndef export():\n    return 3\n")
    assert found(project)[0] == [("api-needs-release-note", "app/api/views.py", 5)]
    write(project.root, "docs/releases/6.1.md", "# 6.1\n- export()\n")
    assert found(project)[0] == []


def test_deleting_the_companion_does_not_count(repo):
    project = project_with_rules(repo)
    write(project.root, "app/models/user.py", "class User:\n    pass\n")
    (project.root / "app/migrations/0001_initial.py").unlink()
    assert [r for r, _, _ in found(project)[0]] == ["model-needs-migration"]


def test_a_narrowed_check_says_it_could_not_judge_the_whole_change(repo):
    project = project_with_rules(repo)
    write(project.root, "app/models/user.py", "class User:\n    name = 2\n")
    write(project.root, "app/migrations/0002_name.py", "# name\n")
    got, report = found(project, paths=["app/models"])
    assert got == []
    assert [c.id for c in report.result.unchecked] == ["model-needs-migration"]
    assert any("about the whole change" in note for note in report.result.notes)


def test_the_edit_hook_waits_for_the_whole_change(repo):
    """After one edit the migration may simply not be written yet: only a whole check judges it."""
    project = project_with_rules(repo)
    write(project.root, "app/models/user.py", "class User:\n    name = 1\n    email = 2\n")
    event = {
        "hook_event_name": "PostToolUse", "tool_name": "Write", "cwd": str(project.root), "session_id": "s",
        "tool_input": {"file_path": str(project.root / "app/models/user.py")},
    }
    err = io.StringIO()
    assert file_hook(io.StringIO(json.dumps(event)), err, io.StringIO()) == 0
    assert "model-needs-migration" not in err.getvalue()

    out = io.StringIO()  # Codex is told at the end of its turn, when the work so far is one change
    assert codex_stop_hook(io.StringIO(json.dumps({"cwd": str(project.root), "hook_event_name": "Stop", "session_id": "s"})), out) == 0
    assert "model-needs-migration" in json.loads(out.getvalue())["systemMessage"]


def test_replay_judges_each_commit_as_a_change(repo):
    project = project_with_rules(repo)
    commit(project.root, "Add email", {"app/models/user.py": "class User:\n    name = 1\n    email = 2\n"}, 1_701_100_000)
    commit(project.root, "Add phone, with its migration", {
        "app/models/user.py": "class User:\n    name = 1\n    email = 2\n    phone = 3\n",
        "app/migrations/0002_phone.py": "# phone\n",
    }, 1_701_200_000)
    got = replay(project, find_rule(project, "model-needs-migration"))
    assert [(f.subject, [(h.file, h.line) for h in f.hits]) for f in got.flagged] == [("Add email", [("app/models/user.py", 3)])]
    text = got.render()
    assert "would have flagged 1 of the last" in text and "line" not in text.split("\n")[-4]
    assert "app/models/user.py:3: no change to app/migrations/**" in text
    assert "Each commit is judged on its own" in text


def test_build_explains_a_change_rule_that_cannot_work(repo, monkeypatch):
    bad = Chunk("x", "body", "x.md", enforce={"kind": "change"})
    assert rule_problems(bad) == ["change enforcement needs `require`: the files that must change too, e.g. ['migrations/**']"]
    assert rule_problems(Chunk("x", "b", "x.md", enforce={"kind": "change", "require": "a/**", "pattern": "("}))[0].startswith(
        "change pattern is not a valid regex")
    project = project_with_rules(repo)
    write(project.root, ".context/rules/needs-ghost.md", MIGRATION.replace("model-needs-migration", "needs-ghost").replace(
        'require: ["app/migrations/**"]', 'require: ["nowhere/**"]'))
    result = build_rules(project)
    assert any("require 'nowhere/**' matches no files yet" in w for w in result.warnings)
    monkeypatch.chdir(project.root)
    assert CliRunner().invoke(app, ["replay", "model-needs-migration"]).exit_code == 0


def stop(project, **extra):
    """What the stop hook does: (exit code, what Claude reads, what only the user is shown)."""
    err, out = io.StringIO(), io.StringIO()
    event = {"hook_event_name": "Stop", "cwd": str(project.root), "session_id": "s", **extra}
    code = stop_hook(io.StringIO(json.dumps(event)), err, out)
    return code, err.getvalue(), json.loads(out.getvalue())["systemMessage"] if out.getvalue() else ""


def new_turn(project, session="s"):
    """The user sends a prompt: a turn starts."""
    event = {"hook_event_name": "UserPromptSubmit", "prompt": "make the buttons blue please", "cwd": str(project.root), "session_id": session}
    assert prompt_hook(io.StringIO(json.dumps(event)), io.StringIO()) == 0


def agent_writes(project, rel, text, session="s", **extra):
    """Claude writes a file, and Claude Code tells the edit hook."""
    write(project.root, rel, text)
    event = {
        "hook_event_name": "PostToolUse", "tool_name": "Write", "cwd": str(project.root), "session_id": session,
        "tool_input": {"file_path": str(project.root / rel), "content": text}, **extra,
    }
    file_hook(io.StringIO(json.dumps(event)), io.StringIO(), io.StringIO())


EMAIL = "class User:\n    name = 1\n    email = 2\n"


def test_claude_code_is_kept_working_when_its_turn_misses_something(repo):
    project = project_with_rules(repo)
    new_turn(project)
    agent_writes(project, "app/models/user.py", EMAIL)
    code, said, shown = stop(project)
    assert code == 2 and shown == ""
    assert "app/models/user.py:3: [model-needs-migration] Changed a model? Add a migration in app/migrations/." in said
    assert "Why: A model change without a migration breaks the next deploy." in said
    assert "before this turn" not in said

    assert stop(project) == (0, "", "")  # said once in a turn: the agent may decide it can't
    assert stop(project, stop_hook_active=True) == (0, "", "")  # already going on because of a stop hook
    assert stop(project, permission_mode="plan") == (0, "", "")

    agent_writes(project, "app/migrations/0002_email.py", "# add email\n")
    new_turn(project)
    assert stop(project) == (0, "", "")


@pytest.mark.parametrize("how", ["unstaged", "staged", "untracked", "committed on the branch"])
def test_the_users_own_unfinished_work_is_not_the_agents_to_finish(repo, how):
    """You changed a model and haven't written its migration yet. You ask Claude to change the CSS."""
    project = project_with_rules(repo)
    if how == "committed on the branch":
        git(project.root, "switch", "-q", "-c", "feature")
    rel = "app/models/order.py" if how == "untracked" else "app/models/user.py"
    write(project.root, rel, EMAIL)
    if how == "staged":
        git(project.root, "add", rel)
    if how == "committed on the branch":
        git(project.root, "add", "-A")
        git(project.root, "commit", "-q", "-m", "Add email")
    new_turn(project)
    agent_writes(project, "app/static/site.css", "button { color: blue; }\n")
    code, said, shown = stop(project)
    assert (code, said) == (0, "")  # Claude is not asked to touch your model
    assert f"{rel}:" in shown and "[model-needs-migration]" in shown and "Claude was not asked to change it" in shown
    new_turn(project)
    agent_writes(project, "app/static/site.css", "button { color: red; }\n")
    assert stop(project) == (0, "", "")  # and you are told once


def test_an_earlier_turn_is_not_this_ones(repo):
    project = project_with_rules(repo)
    new_turn(project)
    agent_writes(project, "app/models/user.py", EMAIL)
    assert stop(project)[0] == 2
    new_turn(project)  # "leave the migration, I'll write it myself; now the CSS"
    agent_writes(project, "app/static/site.css", "button { color: blue; }\n")
    code, said, shown = stop(project)
    assert (code, said) == (0, "") and "[model-needs-migration]" in shown


def test_a_gap_that_was_closed_and_opened_again_is_said_again(repo):
    project = project_with_rules(repo)
    new_turn(project)
    agent_writes(project, "app/models/user.py", EMAIL)
    assert stop(project)[0] == 2
    agent_writes(project, "app/migrations/0002_email.py", "# add email\n")
    assert stop(project, stop_hook_active=True)[0] == 0
    new_turn(project)
    (project.root / "app/migrations/0002_email.py").unlink()
    agent_writes(project, "app/models/user.py", EMAIL + "    phone = 3\n")
    code, said, _ = stop(project)
    assert code == 2 and "[model-needs-migration]" in said


def test_this_turns_gap_comes_first_and_earlier_ones_are_only_mentioned(repo):
    project = project_with_rules(repo)
    write(project.root, "app/api/views.py", "def _helper():\n    return 1\n\n\ndef refund():\n    return 2\n")  # yours
    new_turn(project)
    agent_writes(project, "app/models/user.py", EMAIL)
    code, said, _ = stop(project)
    assert code == 2
    ours, _, earlier = said.partition("before this turn")
    assert "app/models/user.py:3: [model-needs-migration]" in ours and "api-needs-release-note" not in ours
    assert "Don't change that work; mention it to the user" in earlier and "app/api/views.py:5: [api-needs-release-note]" in earlier


def test_sessions_side_by_side_and_helpers(repo):
    project = project_with_rules(repo)
    new_turn(project, "a")
    new_turn(project, "b")
    agent_writes(project, "app/models/user.py", EMAIL, session="a", agent_id="helper-1", agent_type="general-purpose")
    agent_writes(project, "app/static/site.css", "button { color: blue; }\n", session="b")
    assert stop(project, session_id="b")[:2] == (0, "")  # the other session's model is not b's
    assert stop(project, session_id="a")[0] == 2  # a's helper changed it, in a's turn


def test_the_agent_committing_its_work_keeps_it_its_own(repo):
    project = project_with_rules(repo)
    git(project.root, "switch", "-q", "-c", "feature")
    new_turn(project)
    agent_writes(project, "app/models/user.py", EMAIL)
    git(project.root, "commit", "-qam", "Add email")
    assert stop(project)[0] == 2


@pytest.mark.parametrize("state", [None, "not json", "[1, 2]", '{"turn": "x", "this_turn": 5}'])
def test_without_a_record_of_the_turn_nothing_keeps_the_agent_working(repo, state):
    """Sessions started before the upgrade, or whose file was lost or broken: the user is told, no more."""
    project = project_with_rules(repo)
    write(project.root, "app/models/user.py", EMAIL)
    if state is not None:
        write(project.root, ".tiffinai/sessions/s.json", state)
    code, said, shown = stop(project)
    assert (code, said) == (0, "") and "[model-needs-migration]" in shown


def test_the_stop_hook_leaves_line_rules_to_the_edit_hook(repo):
    project = project_with_rules(repo)
    write(project.root, ".context/rules/no-print.md", "---\nid: no-print\npaths: ['app/**']\nenforce: {kind: grep, pattern: 'print\\('}\n---\nNo print.\n")
    new_turn(project)
    agent_writes(project, "app/api/views.py", "def _helper():\n    print(1)\n")
    assert stop(project) == (0, "", "")


def test_init_adds_the_stop_hook_once(repo):
    assert install_claude_hooks(repo)
    settings = json.loads((repo.root / ".claude/settings.json").read_text(encoding="utf-8"))
    assert [h["command"] for e in settings["hooks"]["Stop"] for h in e["hooks"]] == ["tiffinai hook stop"]
    assert not install_claude_hooks(repo)
