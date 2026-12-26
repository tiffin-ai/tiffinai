"""A program that lies in the project never runs in place of the real one."""

import os
import shutil
import subprocess
import sys

import pytest

from tiffinai import project
from tiffinai.checks import check
from tiffinai.changes import whole_file
from tiffinai.chunk import parse_text

from .conftest import git, write

windows = pytest.mark.skipif(os.name != "nt", reason="only Windows looks for programs in the current folder")
RULE = "---\nid: no-todo\npaths: ['app/**']\nwhy: w\nenforce: {kind: grep, pattern: 'TODO', message: Open an issue.}\n---\nNo TODOs.\n"


def without_the_guard() -> dict:
    """As VS Code and a terminal start it: this variable is not set there."""
    return {k: v for k, v in os.environ.items() if k.lower() != "nodefaultcurrentdirectoryinexepath"}


@windows
def test_a_git_in_the_project_is_not_run(repo):
    write(repo.root, ".context/rules/todo.md", RULE)
    write(repo.root, "app/auth/login.py", "x = 1  # TODO\n")
    shutil.copy(os.path.join(os.environ["SystemRoot"], "System32", "whoami.exe"), repo.root / "git.exe")
    planted = subprocess.run(["git", "--version"], cwd=repo.root, env=without_the_guard(), capture_output=True, text=True)
    assert "git version" in planted.stdout  # Python itself starts it from where *it* runs, which here is not the project
    done = subprocess.run([sys.executable, "-m", "tiffinai", "check"], cwd=repo.root, env=without_the_guard(), capture_output=True, text=True)
    assert "app/auth/login.py:1: [no-todo] Open an issue." in done.stdout and done.returncode == 1, done.stdout + done.stderr


@windows
def test_a_rules_command_sees_the_path_only_unless_it_names_the_file(repo, monkeypatch):
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    project.trust_only_the_path()
    write(repo.root, "whoami.cmd", "@echo planted> ran.txt\n@exit /b 0\n")
    write(repo.root, "lint.cmd", "@echo mine> lint.txt\n@exit /b 0\n")
    changes = [whole_file(repo, "app/auth/login.py")]

    def run(cmd):
        rule = parse_text(f"---\nid: r\npaths: ['app/**']\nwhy: w\nenforce: {{kind: lint, cmd: {cmd}, message: m}}\n---\nx\n", ".context/rules/r.md")
        return check(repo, [rule], changes, lambda _rule: True).violations

    assert run("whoami") == [] and not (repo.root / "ran.txt").exists()
    assert run("lint.cmd") == [] and (repo.root / "lint.txt").exists()  # you saw this file's name when you allowed it
    assert project.your_environment().get("NODEFAULTCURRENTDIRECTORYINEXEPATH") is None


def test_your_own_setting_is_kept(monkeypatch):
    monkeypatch.setenv("NoDefaultCurrentDirectoryInExePath", "1")
    project.trust_only_the_path()
    assert any(k.lower() == "nodefaultcurrentdirectoryinexepath" for k in project.your_environment())


def test_a_program_is_only_one_with_a_full_path(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: ".\\gh.EXE")
    assert project.program("gh") is None


def test_checking_writes_nothing_in_git_either(repo):
    """`git diff` would save itself time by writing its index, and hold a lock that a commit of yours could run into."""
    from tiffinai.contribution import make_plan

    path = repo.root / "app/auth/login.py"
    path.write_bytes(path.read_bytes())
    os.utime(path, (1_800_000_000, 1_800_000_000))
    index = repo.root / ".git/index"
    before = index.read_bytes()
    make_plan(repo, ["app/auth/login.py"])
    assert index.read_bytes() == before


def test_names_with_accents_are_files_like_any_other(repo):
    write(repo.root, "app/café.py", "x = 1\n")
    git(repo.root, "add", "-A")
    assert "app/café.py" in repo.tracked_files()


