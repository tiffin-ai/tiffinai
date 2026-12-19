"""What keeps the hooks quick: work skipped only where its answer is known. Timings are measured by
`tiffinai labs profile`; these tests pin down the skipped work itself."""

import io
import json
import sqlite3

from tiffinai import compile as compile_module
from tiffinai import contribution, project as project_module
from tiffinai.compile import _inputs, _listing_stamp
from tiffinai.hooks import codex_stop_hook, stop_hook
from tiffinai.index import SCHEMA_VERSION, Index
from tiffinai.project import Project
from tiffinai.settings import configure_auto_import

from .conftest import git, write
from .test_hooks_cli import run


def git_calls(monkeypatch) -> list:
    calls = []
    real = project_module._git_text

    def counted(root, args):
        calls.append(args)
        return real(root, args)

    monkeypatch.setattr(project_module, "_git_text", counted)
    return calls


def test_finding_the_project_asks_git_only_when_it_must(repo, monkeypatch, tmp_path):
    calls = git_calls(monkeypatch)
    assert Project.find(repo.root).root == repo.root  # the top of a checkout: no need to ask
    nowhere = tmp_path / "nowhere"
    nowhere.mkdir()
    real_has_git = project_module._has_git
    monkeypatch.setattr(project_module, "_has_git", lambda folder: folder == repo.root and real_has_git(folder))
    assert Project.find(nowhere).root == nowhere.resolve()  # in no checkout at all (whatever is above this test's folder)
    monkeypatch.setattr(project_module, "_has_git", real_has_git)
    assert calls == []
    assert Project.find(repo.root / "app" / "auth").root == repo.root  # inside one, git says where its top is
    assert len(calls) == 1
    monkeypatch.setenv("GIT_DIR", str(repo.root / ".git"))  # git decides where the repo is: ask it
    Project.find(repo.root)
    assert len(calls) == 2


def test_a_worktree_remembers_its_instruction_files(repo, monkeypatch, tmp_path):
    write(repo.root, "AGENTS.md", "# App\n\nUse four spaces.\n")
    git(repo.root, "add", "AGENTS.md")
    git(repo.root, "commit", "-q", "-m", "Instructions")
    tree = tmp_path / "tree"
    git(repo.root, "worktree", "add", "-q", "--detach", str(tree))
    project = Project(tree.resolve())
    project.context_dir.mkdir()
    configure_auto_import(project, True)
    stamp = _listing_stamp(project)
    assert stamp is not None  # its git index is in the main checkout's .git, which its .git file names
    with Index(project.db_path) as index:
        _inputs(project, index)  # lists the files once, and remembers them
        monkeypatch.setattr(Project, "tracked_files", lambda self: (_ for _ in ()).throw(AssertionError("listed again")))
        assert "AGENTS.md" in _inputs(project, index).sources
    git(tree, "rm", "-q", "--cached", "AGENTS.md")  # its index changes: the stamp does too
    assert _listing_stamp(project) != stamp


def stop_event(repo, session="s1"):
    return io.StringIO(json.dumps({"hook_event_name": "Stop", "cwd": str(repo.root), "session_id": session}))


def test_stopping_asks_git_nothing_without_a_rule_about_the_whole_change(repo, monkeypatch):
    run(repo, monkeypatch, "init")
    write(repo.root, ".context/rules/todo.md", "---\nid: no-todo\nenforce: {kind: grep, pattern: 'TODO'}\n---\nNo TODOs.\n")
    run(repo, monkeypatch, "build")
    planned = []
    real = contribution.make_plan
    monkeypatch.setattr(contribution, "make_plan", lambda *a, **k: planned.append(1) or real(*a, **k))
    write(repo.root, "app/models/user.py", "x = 1\n")
    assert stop_hook(stop_event(repo), io.StringIO(), io.StringIO()) == 0
    assert planned == []  # a grep rule is checked on each edit, never at the end
    write(repo.root, ".context/rules/m.md", "---\nid: m\nenforce: {kind: change, require: ['app/migrations/**']}\npaths: ['app/models/**']\n---\nMigrate.\n")
    err = io.StringIO()
    assert stop_hook(stop_event(repo, "s2"), err, io.StringIO()) == 0  # the model change wasn't this turn's
    assert planned == [1]


def test_codex_stop_skips_the_plan_only_without_checks(repo, monkeypatch):
    run(repo, monkeypatch, "init")
    planned = []
    real = contribution.make_plan
    monkeypatch.setattr(contribution, "make_plan", lambda *a, **k: planned.append(1) or real(*a, **k))
    for rule in (None, "---\nid: no-todo\nenforce: {kind: grep, pattern: 'TODO'}\n---\nNo TODOs.\n"):
        if rule:
            write(repo.root, ".context/rules/todo.md", rule)
        write(repo.root, "app/a.py", "x = 1  # TODO\n")
        out = io.StringIO()
        assert codex_stop_hook(stop_event(repo), out) == 0
    assert planned == [1] and "no-todo" in out.getvalue()


def test_the_schema_is_written_once(tmp_path):
    path = tmp_path / "index.db"
    with Index(path) as index:
        assert index.db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    statements = []
    with Index(path) as index:
        index.db.set_trace_callback(statements.append)
        index.get_meta("x")
    assert not any("CREATE" in s for s in statements)
    old = sqlite3.connect(tmp_path / "old.db")  # an index from before: no version, so it gets the schema
    old.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    old.commit()
    old.close()
    with Index(tmp_path / "old.db") as index:
        assert index.db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        index.db.execute("SELECT * FROM cochange").fetchall()


def test_rules_are_listed_again_without_a_stamp(repo, monkeypatch):
    """Where git's index can't be found, nothing is remembered: listing again is slower, never wrong."""
    monkeypatch.setattr(compile_module, "_git_dir", lambda root: None)
    assert _listing_stamp(repo) is None
