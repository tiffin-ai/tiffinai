"""What `init` says it set up, and `tiffinai doctor`: guidance apart from checks, and nothing changed."""

import json
import sys

import pytest
from typer.testing import CliRunner

from tiffinai import doctor
from tiffinai.cli import app
from tiffinai.doctor import count_rules

from .conftest import git, write

runner = CliRunner()


def run(repo, monkeypatch, *args):
    monkeypatch.chdir(repo.root)
    return runner.invoke(app, list(args))


def rule(repo, name, enforce=""):
    write(repo.root, f".context/rules/{name}.md", f"---\nid: {name}\npaths: ['app/**']\n{enforce}---\nText of {name}.\n")


def test_init_says_when_nothing_is_checked_yet(repo, monkeypatch):
    write(repo.root, "CLAUDE.md", "# App\n\n## Testing\n\nRun the tests with pytest before you push.\n")
    result = run(repo, monkeypatch, "init")
    assert result.exit_code == 0, result.output
    assert "Tiffin AI is ready." in result.output
    assert "none yet: agents get your instructions as guidance, but nothing is checked" in result.output
    assert "from your instruction files" in result.output and "indexed" not in result.output
    assert "Next: ask your agent: \"Run `tiffinai suggest` and follow it.\"" in result.output


def test_init_without_instructions_suggests_a_first_check(repo, monkeypatch):
    assert "Next: write your first check" in run(repo, monkeypatch, "init").output  # no GitHub remote: mining can't help yet
    git(repo.root, "remote", "add", "origin", "https://github.com/example/app.git")
    assert "Next: run `tiffinai mine`" in run(repo, monkeypatch, "init").output


def test_each_rule_is_counted_once_where_it_belongs(repo, monkeypatch):
    run(repo, monkeypatch, "init")
    write(repo.root, "AGENTS.md", "# App\n\n## Style\n\nKeep functions short and name them for what they do.\n")
    rule(repo, "guide")
    rule(repo, "blocks", "enforce: {kind: grep, pattern: 'breakpoint\\('}\n")
    rule(repo, "tries", "enforce: {kind: grep, pattern: 'TODO', mode: trial}\n")
    rule(repo, "lints", f"enforce: {{kind: lint, cmd: '\"{sys.executable}\" -c pass'}}\n")
    write(repo.root, ".context/rules/_draft.md", "---\nid: draft\n---\nNot yet.\n")
    write(repo.root, ".context/rules/broken.md", "---\nunclosed: [\n---\n")
    rules = count_rules(repo)
    assert (rules.guidance, rules.blocking, rules.trial, rules.checks) == (1, 2, 1, 3)
    assert (rules.imported, rules.known) == (0, 1)  # with no CLAUDE.md beside it, both agents read AGENTS.md themselves
    assert rules.waiting == ["lints"] and rules.drafts == 1  # init's two examples are not drafts
    assert list(rules.rejected) == [".context/rules/broken.md"]
    out = run(repo, monkeypatch, "doctor").output
    assert "2 that fail a change, 1 on trial" in out and "lints runs a command you haven't allowed" in out
    assert "1 not in use" in out and "broken.md" in out


def test_guidance_counts_only_what_an_agent_is_sent(repo, monkeypatch):
    """Sections every agent reads itself are not guidance Tiffin AI adds: counting them made a long AGENTS.md look like a lot."""
    write(repo.root, "AGENTS.md", "# App\n\n## Style\n\nKeep functions short and name them for what they do.\n")
    write(repo.root, "CLAUDE.md", "@AGENTS.md\n")  # Claude Code reads AGENTS.md through this, and Codex reads it anyway
    run(repo, monkeypatch, "init")
    rules = count_rules(repo)
    assert (rules.imported, rules.known, rules.core) == (0, 1, "template")
    out = run(repo, monkeypatch, "doctor").output
    assert "1 sections of your instruction files, which every agent reads itself" in out and "core.md is still the template" in out
    write(repo.root, "CLAUDE.md", "# App\n\n## Testing\n\nRun the tests with pytest before you push.\n")  # Codex doesn't read CLAUDE.md
    write(repo.root, ".context/core.md", "# Project core\nPython 3.12.\n")
    rules = count_rules(repo)
    assert rules.imported >= 1 and rules.core == "set"


def snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file() and ".git" not in p.parts}


def test_doctor_changes_nothing_and_says_all_is_well(repo, monkeypatch):
    run(repo, monkeypatch, "init")
    rule(repo, "blocks", "enforce: {kind: grep, pattern: 'breakpoint\\('}\n")  # the index is now older than the rules
    monkeypatch.setattr(doctor.shutil, "which", lambda name: f"/usr/bin/{name}")
    before = snapshot(repo.root)
    result = run(repo, monkeypatch, "doctor")
    assert snapshot(repo.root) == before
    assert result.exit_code == 0, result.output
    assert "older than the rule files" in result.output and result.output.rstrip().endswith("Nothing to fix.")
    assert "Claude Code asks you to trust them" in result.output  # set up, which is not the same as running
    data = json.loads(run(repo, monkeypatch, "doctor", "--format", "json").output)
    assert data["status"] == "ok" and [s["name"] for s in data["sections"]] == ["Tiffin AI", "Project", "Rules", "Agents", "Optional"]


@pytest.mark.parametrize("damage, status, says", [
    (lambda root: write(root, ".claude/settings.json", "{not json"), "error", ".claude/settings.json can't be read"),
    (lambda root: _drop(root, "Stop"), "warn", "without Stop: set up by an older version"),
    (lambda root: _twice(root, "Stop"), "warn", "Stop is in .claude/settings.json more than once"),
    (lambda root: write(root, ".codex/config.toml", "[mcp_servers\n"), "error", ".codex/config.toml is not valid TOML"),
])
def test_doctor_finds_what_is_wrong_and_says_what_to_do(repo, monkeypatch, damage, status, says):
    if sys.version_info < (3, 11) and "TOML" in says:
        pytest.skip("Python 3.10 has no TOML reader")
    run(repo, monkeypatch, "init")
    damage(repo.root)
    monkeypatch.setattr(doctor.shutil, "which", lambda name: f"/usr/bin/{name}")
    result = run(repo, monkeypatch, "doctor")
    assert result.exit_code == 1 and says in result.output
    assert json.loads(run(repo, monkeypatch, "doctor", "--format", "json").output)["status"] == status


def _settings(root):
    return json.loads((root / ".claude/settings.json").read_text(encoding="utf-8"))


def _drop(root, event):
    data = _settings(root)
    del data["hooks"][event]
    write(root, ".claude/settings.json", json.dumps(data))


def _twice(root, event):
    data = _settings(root)
    data["hooks"][event] *= 2
    write(root, ".claude/settings.json", json.dumps(data))


def test_doctor_says_when_agents_cannot_find_tiffinai(repo, monkeypatch):
    run(repo, monkeypatch, "init")
    monkeypatch.setattr(doctor.shutil, "which", lambda name: None)
    result = run(repo, monkeypatch, "doctor")
    assert result.exit_code == 1 and "agents run `tiffinai` for their hooks" in result.output and "uv tool install tiffinai" in result.output
    assert "`tiffinai mine` needs it" in result.output  # no gh either: a note, not a problem


def test_doctor_in_a_project_that_is_not_set_up(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 1 and "this project isn't set up" in result.output and "Run `tiffinai init`." in result.output
    assert not (tmp_path / ".tiffinai").exists() and not (tmp_path / ".context").exists()
