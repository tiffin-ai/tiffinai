import io
import json

from typer.testing import CliRunner

from tiffinai.cli import app
from tiffinai.hooks import install_claude_hooks, install_mcp_config, post_edit_hook, prompt_hook
from tiffinai.report import analyse, claude_project_dir

from .conftest import write

runner = CliRunner()


def run(repo, monkeypatch, *args):
    monkeypatch.chdir(repo.root)
    return runner.invoke(app, list(args))


def test_init_build_learn_route_check(repo, monkeypatch):
    r = run(repo, monkeypatch, "init", "--codeowner", "@me")
    assert r.exit_code == 0, r.output
    assert (repo.root / ".context/core.md").exists()
    assert ".tiffinai/" in (repo.root / ".gitignore").read_text()
    assert "/.context/ @me" in (repo.root / ".github/CODEOWNERS").read_text()
    settings = json.loads((repo.root / ".claude/settings.json").read_text())
    assert settings["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"] == "tiffinai hook prompt"
    assert json.loads((repo.root / ".mcp.json").read_text())["mcpServers"]["tiffinai"]["args"] == ["serve"]

    r = run(repo, monkeypatch, "build")
    assert r.exit_code == 0, r.output
    assert "Indexed 0 chunks (0 enforced as code)" in r.output  # the samples start with _: never sent
    enable_sample(repo)
    r = run(repo, monkeypatch, "build")
    assert "Indexed 1 chunks (1 enforced as code)" in r.output
    r = run(repo, monkeypatch, "learn")
    assert "Learned from 5 commits" in r.output

    r = run(repo, monkeypatch, "map", "session timeout in login")
    assert r.exit_code == 0 and "app/auth/session.py" in r.output
    r = run(repo, monkeypatch, "route", "session timeout in login")
    assert r.exit_code == 0 and "Project core" in r.output
    r = run(repo, monkeypatch, "explain", "session timeout in login")
    assert r.exit_code == 0 and "Starting map:" in r.output

    write(repo.root, "app/auth/login.py", "def login_user(name):\n    breakpoint()\n")
    r = run(repo, monkeypatch, "check")
    assert r.exit_code == 1 and "example-no-breakpoints" in r.output


def test_init_is_idempotent(repo, monkeypatch):
    run(repo, monkeypatch, "init")
    install_claude_hooks(repo)
    install_mcp_config(repo)
    settings = json.loads((repo.root / ".claude/settings.json").read_text())
    assert len(settings["hooks"]["PostToolUse"]) == 1


def test_build_fails_on_secret(repo, monkeypatch):
    run(repo, monkeypatch, "init")
    write(repo.root, ".context/rules/leak.md", "---\nid: leak\n---\npassword = 'hunter2hunter2'\n")
    r = run(repo, monkeypatch, "build")
    assert r.exit_code == 1 and "password" in r.output


def test_prompt_hook_outputs_context(repo, monkeypatch):
    run(repo, monkeypatch, "init")
    run(repo, monkeypatch, "build")
    run(repo, monkeypatch, "learn")
    out = io.StringIO()
    event = {"prompt": "fix the session timeout in the login flow", "cwd": str(repo.root)}
    assert prompt_hook(io.StringIO(json.dumps(event)), out) == 0
    payload = json.loads(out.getvalue())["hookSpecificOutput"]
    assert payload["hookEventName"] == "UserPromptSubmit"
    assert "app/auth/session.py" in payload["additionalContext"]


def test_prompt_hook_never_fails(tmp_path):
    out = io.StringIO()
    assert prompt_hook(io.StringIO("not json"), out) == 0
    assert prompt_hook(io.StringIO(json.dumps({"prompt": "x" * 50, "cwd": str(tmp_path)})), out) == 0
    assert out.getvalue() == ""


def enable_sample(repo) -> None:
    """Turn init's sample enforced rule into a real one, the way a user would: copy it without the _."""
    rules = repo.root / ".context/rules"
    (rules / "no-breakpoints.md").write_text((rules / "_example-no-breakpoints.md").read_text())


def test_post_edit_hook_reports_violations(repo, monkeypatch):
    run(repo, monkeypatch, "init")
    enable_sample(repo)
    run(repo, monkeypatch, "build")
    write(repo.root, "app/auth/login.py", "def f():\n    breakpoint()\n")
    err = io.StringIO()
    event = {"tool_name": "Edit", "tool_input": {"file_path": str(repo.root / "app/auth/login.py")}, "cwd": str(repo.root)}
    assert post_edit_hook(io.StringIO(json.dumps(event)), err) == 2
    assert "example-no-breakpoints" in err.getvalue()
    write(repo.root, "app/auth/login.py", "def f():\n    return 1\n")
    assert post_edit_hook(io.StringIO(json.dumps(event)), io.StringIO()) == 0


def test_report(tmp_path):
    lines = [
        {"type": "user", "message": {"role": "user", "content": "please fix the bug in login"}},
        {"type": "assistant", "message": {"id": "m1", "content": [{"type": "tool_use", "id": "t1", "name": "Read", "input": {}}],
                                          "usage": {"input_tokens": 100, "cache_read_input_tokens": 900, "output_tokens": 20}}},
        {"type": "assistant", "message": {"id": "m1", "content": [{"type": "text", "text": "reading"}],
                                          "usage": {"input_tokens": 100, "cache_read_input_tokens": 900, "output_tokens": 20}}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "x" * 4000}]}},
    ]
    path = tmp_path / "s.jsonl"
    path.write_text("\n".join(json.dumps(line) for line in lines))
    rep = analyse(path)
    assert rep.turns == 1 and rep.usage["cache_read_input_tokens"] == 900  # streamed parts not double-counted
    assert rep.tool_output_tokens["Read"] == 1000 and rep.tool_calls["Read"] == 1
    assert "Read (1 calls)" in rep.render()


def test_claude_project_dir_encoding(tmp_path):
    from pathlib import PureWindowsPath

    assert claude_project_dir(PureWindowsPath(r"C:\wamp64\www\tiffinai"), tmp_path).name == "C--wamp64-www-tiffinai"
