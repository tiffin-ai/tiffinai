"""`tiffinai replay`: what a rule would have said about past changes."""

import json

import pytest
from typer.testing import CliRunner

from tiffinai import cli
from tiffinai.chunk import Chunk
from tiffinai.cli import app
from tiffinai.replay import ReplayError, find_rule, pattern_rule, replay

from .conftest import commit, git, write

RULE = "---\nid: no-old-login\npaths: ['app/**']\nenforce: {kind: grep, pattern: 'old_login\\('}\n---\nUse sign_in().\n"


@pytest.fixture
def history(repo):
    """Two changes a rule against old_login() would have caught, and some it must leave alone."""
    commit(repo.root, "Call it", {"app/a.py": "old_login(1)\nx = 1\n", "docs/a.md": "old_login(1)\n"}, 1_700_500_000)
    commit(repo.root, "Indent it", {"app/a.py": "if x:\n    old_login(1)\nx = 1\n"}, 1_700_600_000)
    commit(repo.root, "Call it | twice", {"app/b.py": "old_login(2)\nold_login(3)\n"}, 1_700_700_000)
    commit(repo.root, "Remove one", {"app/a.py": "x = 1\n"}, 1_700_800_000)
    git(repo.root, "switch", "-q", "-c", "side", "HEAD~1")
    commit(repo.root, "On the side", {"app/c.py": "old_login(4)\n"}, 1_700_900_000)
    git(repo.root, "switch", "-q", "master")
    git(repo.root, "merge", "-q", "--no-ff", "-m", "Merge side", "side")
    return repo


def test_each_commit_is_judged_on_what_it_added(history):
    write(history.root, ".context/rules/_no-old-login.md", RULE)  # a draft: not in force yet
    got = replay(history, find_rule(history, "no-old-login"))
    assert [(f.subject, [(h.file, h.line) for h in f.hits]) for f in got.flagged] == [
        ("On the side", [("app/c.py", 1)]),  # once, not again with the merge
        ("Call it | twice", [("app/b.py", 1), ("app/b.py", 2)]),
        ("Call it", [("app/a.py", 1)]),
    ]
    assert (got.commits, got.relevant) == (10, 9)  # 5 commits of the fixture and 5 of ours; one changed only docs
    assert (got.today, got.today_files) == (3, 2)
    text = got.render()
    assert "would have flagged 3 of the last 10 commits (4 lines)" in text
    assert "3 lines in 2 files match today. Nobody is asked to fix those" in text
    assert [f.subject for f in replay(history, find_rule(history, "no-old-login"), n=1).flagged] == ["On the side"]


def test_a_pattern_can_be_tried_before_it_is_a_rule(history, monkeypatch):
    monkeypatch.chdir(history.root)
    r = CliRunner().invoke(app, ["replay", "--pattern", r"old_login\(", "--paths", "docs/**", "--json"])
    data = json.loads(r.output)
    assert [f["subject"] for f in data["flagged"]] == ["Call it"] and data["relevant"] == 2
    assert "says nothing about the rule yet" in replay(history, pattern_rule("x", ["nowhere/**"])).render()
    assert "the pattern misses it" in replay(history, pattern_rule("never_there", ["app/**"])).render()


def test_replay_refuses_what_it_cannot_do(history, monkeypatch, tmp_path):
    monkeypatch.chdir(history.root)
    write(history.root, ".context/rules/lint.md", "---\nid: lint\nenforce: {kind: lint, cmd: 'echo x > ran'}\n---\nx\n")
    write(history.root, ".context/rules/plain.md", "---\nid: plain\n---\nBe kind.\n")
    for args, why in (
        (["lint"], "runs a command"), (["plain"], "nothing to replay"), (["nope"], "no rule called"), ([], "Name a rule"),
        (["lint", "--pattern", "x"], "Name a rule"), (["plain", "--paths", "x"], "--paths goes with --pattern"),
        (["--pattern", "("], "not a valid regex"), (["--pattern", "x", "--branch=--output=ran"], "is not a branch"),
        (["--pattern", "x", "--branch", "nope"], "failed"),
    ):
        r = CliRunner().invoke(app, ["replay", *args])
        assert r.exit_code == 2 and why in r.output, args
    assert not (history.root / "ran").exists()
    outside = tmp_path / "rule.md"
    outside.write_text(RULE, encoding="utf-8")
    assert find_rule(history, str(outside)).id == "no-old-login"
    with pytest.raises(ReplayError):
        find_rule(history, str(tmp_path / "gone.md"))


def test_windows_does_not_turn_a_pattern_into_file_names(monkeypatch):
    seen = {}
    monkeypatch.setattr(cli, "app", lambda **kw: seen.update(kw))
    for command, expand in (("replay", False), ("check", True)):
        monkeypatch.setattr("sys.argv", ["tiffinai", command, "src/**/*.py"])
        cli.main()
        assert seen["windows_expand_args"] is expand


def test_a_binary_file_counts_for_rules_about_the_change(repo):
    """`git log --patch` shows no lines of a binary file, only that it differs. A new font still needs its licence."""
    rule = Chunk(id="fonts-are-logged", body="", source="", paths=["public/**"], enforce={"kind": "change", "require": ["LICENCES.md"]})

    def add(name: bytes | str, data: bytes, message: str, ts: int, **others: str) -> None:
        path = repo.root / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(data)
        commit(repo.root, message, others, ts)

    add("public/a and b/public/a.woff2".replace("/public/a", "-a"), b"\0one", "Not logged", 1_800_000_000)
    add("public/c.woff2", b"\0two", "Logged", 1_800_000_100, **{"LICENCES.md": "c\n"})
    add("public/c.woff2", b"\0three", "Replaced", 1_800_000_200)
    (repo.root / "public/c.woff2").unlink()
    commit(repo.root, "Removed", {}, 1_800_000_300)
    result = replay(repo, rule)
    assert [f.subject for f in result.flagged] == ["Replaced", "Not logged"]
    assert result.flagged[1].hits[0].file == "public/a and b-a.woff2"
    assert replay(repo, pattern_rule("one", [])).flagged == []  # a rule about no file in particular leaves binary files alone
