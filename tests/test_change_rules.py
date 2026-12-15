"""`change` rules: when some files change, another one must change too ("models changed, so a migration")."""

import io
import json

from typer.testing import CliRunner

from tiffinai.checks import rule_problems
from tiffinai.chunk import Chunk
from tiffinai.cli import app
from tiffinai.compile import build_rules
from tiffinai.contribution import make_plan, run_plan
from tiffinai.hooks import codex_stop_hook, file_hook, stop_hook
from tiffinai.install import install_claude_hooks
from tiffinai.replay import find_rule, replay

from .conftest import commit, write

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
    err = io.StringIO()
    event = {"hook_event_name": "Stop", "cwd": str(project.root), "session_id": "s", **extra}
    return stop_hook(io.StringIO(json.dumps(event)), err), err.getvalue()


def test_claude_code_is_kept_working_when_the_change_misses_something(repo):
    project = project_with_rules(repo)
    write(project.root, "app/models/user.py", "class User:\n    name = 1\n    email = 2\n")
    code, said = stop(project)
    assert code == 2
    assert "app/models/user.py:3: [model-needs-migration] Changed a model? Add a migration in app/migrations/." in said
    assert "Why: A model change without a migration breaks the next deploy." in said

    assert stop(project) == (0, "")  # said once in a session: the agent may decide it can't
    assert stop(project, session_id="other", stop_hook_active=True) == (0, "")  # already going on because of a stop hook
    assert stop(project, session_id="third", permission_mode="plan") == (0, "")

    write(project.root, "app/migrations/0002_email.py", "# add email\n")
    assert stop(project, session_id="fourth") == (0, "")


def test_the_stop_hook_leaves_line_rules_to_the_edit_hook(repo):
    project = project_with_rules(repo)
    write(project.root, ".context/rules/no-print.md", "---\nid: no-print\npaths: ['app/**']\nenforce: {kind: grep, pattern: 'print\\('}\n---\nNo print.\n")
    write(project.root, "app/api/views.py", "def _helper():\n    print(1)\n")
    assert stop(project) == (0, "")


def test_init_adds_the_stop_hook_once(repo):
    assert install_claude_hooks(repo)
    settings = json.loads((repo.root / ".claude/settings.json").read_text(encoding="utf-8"))
    assert [h["command"] for e in settings["hooks"]["Stop"] for h in e["hooks"]] == ["tiffinai hook stop"]
    assert not install_claude_hooks(repo)
