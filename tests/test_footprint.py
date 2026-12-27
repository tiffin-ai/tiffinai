"""`init --dry-run` says what `init` would write, and `uninstall` takes out only what is Tiffin AI's."""

import json

from typer.testing import CliRunner

from tiffinai import cli
from tiffinai.cli import app
from tiffinai.project import Project

from .conftest import write

THEIRS = {
    "hooks": {
        "PostToolUse": [{"matcher": "Edit", "hooks": [{"type": "command", "command": "prettier --write"}]}],
        "Stop": [{"hooks": [{"type": "command", "command": "notify-send done"}]}],
    },
    "permissions": {"allow": ["Bash(ls)"]},
}


def run(project: Project, monkeypatch, *args):
    monkeypatch.chdir(project.root)
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    return CliRunner().invoke(app, list(args))


def snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file() and ".git" not in p.parts}


def test_dry_run_lists_what_init_writes_and_writes_nothing(repo, monkeypatch):
    write(repo.root, ".claude/settings.json", json.dumps(THEIRS))
    before = snapshot(repo.root)
    result = run(repo, monkeypatch, "init", "--dry-run")
    assert result.exit_code == 0, result.output
    assert snapshot(repo.root) == before
    out = result.output
    for line in ("create .context/core.md", "change .claude/settings.json: Claude Code hooks",
                 "create .mcp.json: the tiffinai MCP server", "create .codex/hooks.json: Codex hooks",
                 "create .codex/config.toml", "create .gitignore", "Nothing was changed."):
        assert line in out, line
    assert run(repo, monkeypatch, "init").exit_code == 0
    again = run(repo, monkeypatch, "init", "--dry-run")
    assert "change nothing: it is already set up" in again.output


def test_uninstall_takes_out_only_ours_and_can_run_twice(repo, monkeypatch):
    write(repo.root, ".claude/settings.json", json.dumps(THEIRS))
    write(repo.root, ".mcp.json", json.dumps({"mcpServers": {"other": {"command": "x"}}}))
    write(repo.root, ".codex/config.toml", 'model = "o4"\n')
    assert run(repo, monkeypatch, "init").exit_code == 0
    write(repo.root, ".context/rules/mine.md", "---\nid: mine\n---\nKeep me.\n")

    preview = run(repo, monkeypatch, "uninstall", "--dry-run")
    assert preview.exit_code == 0 and "would: .claude/settings.json: took out 4 Tiffin AI hooks" in preview.output
    assert "tiffinai hook prompt" in (repo.root / ".claude/settings.json").read_text(encoding="utf-8")

    result = run(repo, monkeypatch, "uninstall")
    assert result.exit_code == 0, result.output
    assert json.loads((repo.root / ".claude/settings.json").read_text(encoding="utf-8")) == THEIRS
    assert json.loads((repo.root / ".mcp.json").read_text(encoding="utf-8")) == {"mcpServers": {"other": {"command": "x"}}}
    assert (repo.root / ".codex/config.toml").read_text(encoding="utf-8") == 'model = "o4"\n'
    assert not (repo.root / ".codex/hooks.json").exists()  # only ours was in it
    assert (repo.root / ".context/rules/mine.md").is_file() and (repo.root / ".tiffinai").is_dir()
    assert ".tiffinai/" in (repo.root / ".gitignore").read_text(encoding="utf-8")  # the index is still there
    assert "kept: .context/" in result.output and "uv tool uninstall tiffinai" in result.output
    # uv knows the tool only by the name it was installed by
    assert "uv tool uninstall tiffinboxai" in result.output and "`uv tool list` shows it" in result.output

    assert "nothing to take out" in run(repo, monkeypatch, "uninstall").output
    result = run(repo, monkeypatch, "uninstall", "--index")
    assert result.exit_code == 0 and not (repo.root / ".tiffinai").exists()
    assert not (repo.root / ".gitignore").exists()  # init made it, for that line alone


def test_uninstall_leaves_what_was_changed_by_hand(repo, monkeypatch):
    assert run(repo, monkeypatch, "init").exit_code == 0
    write(repo.root, ".mcp.json", json.dumps({"mcpServers": {"tiffinai": {"command": "/opt/tiffinai", "args": ["serve"]}}}))
    result = run(repo, monkeypatch, "uninstall")
    assert "the tiffinai server was changed by hand; left as it is" in result.output
    assert "tiffinai" in json.loads((repo.root / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]


def test_uninstall_reports_a_broken_settings_file(repo, monkeypatch):
    write(repo.root, ".claude/settings.json", "{not json")
    result = run(repo, monkeypatch, "uninstall")
    assert result.exit_code == 0 and "can't be read" in result.output
    assert (repo.root / ".claude/settings.json").read_text(encoding="utf-8") == "{not json"


def test_check_without_checks_says_what_to_try(repo, monkeypatch):
    write(repo.root, ".context/rules/guide.md", "---\nid: guide\n---\nBe kind.\n")
    result = run(repo, monkeypatch, "check", "--base", "HEAD")
    assert "Nothing was checked: no rule in .context/ has a check" in result.output
    assert "Try: tiffinai demo" in result.output and "tiffinai rule add" in result.output


def test_doctor_without_checks_points_at_rule_add(repo, monkeypatch):
    write(repo.root, ".context/rules/guide.md", "---\nid: guide\n---\nBe kind.\n")
    assert "Write one with `tiffinai rule add`" in run(repo, monkeypatch, "doctor", "--format", "json").output
