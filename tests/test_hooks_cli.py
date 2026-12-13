import io
import json
import subprocess
import sys
from pathlib import Path

from typer.testing import CliRunner

from tiffinai.approval import Approvals
from tiffinai.chunk import load_chunks
from tiffinai.cli import app
from tiffinai.compile import build_rules
from tiffinai.hooks import file_hook, prompt_hook
from tiffinai.install import install_claude_hooks, install_mcp_config
from tiffinai.project import Project
from tiffinai.report import analyse, claude_project_dir

from .conftest import commit, git, write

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
    assert len(settings["hooks"]["PostToolUse"]) == len(settings["hooks"]["SubagentStart"]) == 1
    assert settings["hooks"]["SubagentStart"][0]["hooks"][0]["command"] == "tiffinai hook subagent-start"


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
    assert "Project core" in payload["additionalContext"]
    assert "app/auth/session.py" not in payload["additionalContext"]  # the map is off...
    assert run(repo, monkeypatch, "settings", "map", "on").exit_code == 0
    out = io.StringIO()
    assert prompt_hook(io.StringIO(json.dumps(event)), out) == 0
    assert "app/auth/session.py" in out.getvalue()  # ...until you turn it on
    run(repo, monkeypatch, "settings", "map", "off")
    out = io.StringIO()
    assert prompt_hook(io.StringIO(json.dumps(event)), out) == 0
    assert "app/auth/session.py" not in out.getvalue()


def test_prompt_hook_never_fails(tmp_path):
    out = io.StringIO()
    assert prompt_hook(io.StringIO("not json"), out) == 0
    assert prompt_hook(io.StringIO(json.dumps({"prompt": "x" * 50, "cwd": str(tmp_path)})), out) == 0
    assert out.getvalue() == ""


def enable_sample(repo) -> None:
    """Turn init's sample enforced rule into a real one, the way a user would: copy it without the _."""
    rules = repo.root / ".context/rules"
    (rules / "no-breakpoints.md").write_text((rules / "_example-no-breakpoints.md").read_text())


def test_file_hook_reports_violations(repo, monkeypatch):
    run(repo, monkeypatch, "init")
    enable_sample(repo)
    run(repo, monkeypatch, "build")
    write(repo.root, "app/auth/login.py", "def f():\n    breakpoint()\n")
    err = io.StringIO()
    event = {"tool_name": "Edit", "tool_input": {"file_path": str(repo.root / "app/auth/login.py")}, "cwd": str(repo.root)}
    assert file_hook(io.StringIO(json.dumps(event)), err) == 2
    assert "example-no-breakpoints" in err.getvalue()
    write(repo.root, "app/auth/login.py", "def f():\n    return 1\n")
    assert file_hook(io.StringIO(json.dumps(event)), io.StringIO()) == 0


def after_edit(repo, text, file="app/auth/login.py", session="s1"):
    """Write a file the way the agent does, and return what the edit hook answers: (exit code, to Claude, context)."""
    write(repo.root, file, text)
    event = {"tool_name": "Edit", "tool_input": {"file_path": str(repo.root / file)}, "cwd": str(repo.root), "session_id": session}
    out, err = io.StringIO(), io.StringIO()
    code = file_hook(io.StringIO(json.dumps(event)), err, out)
    context = json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"] if out.getvalue() else ""
    return code, err.getvalue(), context


def test_the_edit_hook_only_blocks_on_new_lines(repo, monkeypatch):
    commit(repo.root, "An old problem", {"app/auth/login.py": "def f():\n    breakpoint()\n"}, 1_700_500_000)
    run(repo, monkeypatch, "init")
    enable_sample(repo)
    run(repo, monkeypatch, "build")
    assert after_edit(repo, "def f():\n    breakpoint()\n    return 1\n")[0] == 0  # not this edit's doing
    code, err, _ = after_edit(repo, "def f():\n    breakpoint()\n    return 1\n\n\ndef g():\n    breakpoint()\n")
    assert code == 2 and "login.py:7:" in err and "login.py:2:" not in err
    assert after_edit(repo, "breakpoint()\n", "app/new.py")[0] == 2  # git doesn't know this file yet
    assert after_edit(repo, "breakpoint()\n", "../outside.py")[0] == 0


def test_the_edit_hook_runs_no_command_you_have_not_allowed(repo, monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    for name in ("CI", "GITHUB_ACTIONS"):
        monkeypatch.delenv(name, raising=False)
    run(repo, monkeypatch, "init")
    write(repo.root, "lint.py", "import sys; open('ran', 'w').close(); sys.exit('bad style')\n")
    write(repo.root, ".context/rules/lint.md", f"---\nid: lint\npaths: ['app/**']\nenforce: {{kind: lint, cmd: '\"{sys.executable}\" lint.py'}}\n---\nx\n")
    run(repo, monkeypatch, "build")
    code, err, context = after_edit(repo, "x = 1\n")
    assert code == 0 and not (repo.root / "ran").exists()
    assert "Not checked: lint." in context and "Only they can, with `tiffinai approve`" in context
    assert after_edit(repo, "x = 2\n")[2] == ""  # said once per session
    Approvals(repo).approve([c for c in load_chunks(repo.context_dir, repo.root)[0] if c.id == "lint"])
    code, err, _ = after_edit(repo, "x = 3\n")
    assert code == 2 and "bad style" in err and (repo.root / "ran").exists()


def test_the_edit_hook_passes_on_errors_on_lines_the_edit_left_alone(repo, monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    for name in ("CI", "GITHUB_ACTIONS"):
        monkeypatch.delenv(name, raising=False)
    run(repo, monkeypatch, "init")
    commit(repo.root, "A linter", {
        "lint.py": "import sys; sys.exit('app/auth/login.py:1: E1 old')\n", "app/auth/login.py": "a = 1\nb = 2\n",
        ".context/rules/lint.md": f"---\nid: lint\npaths: ['app/**']\nenforce: {{kind: lint, cmd: '\"{sys.executable}\" lint.py'}}\n---\nx\n",
    }, 1_700_500_000)
    run(repo, monkeypatch, "build")
    Approvals(repo).approve([c for c in load_chunks(repo.context_dir, repo.root)[0] if c.id == "lint"])
    code, err, context = after_edit(repo, "a = 1\nb = 3\n")
    assert code == 0 and "did not change, please look" in context and "E1 old" in context


def test_a_rule_on_trial_never_blocks_an_edit(repo, monkeypatch):
    run(repo, monkeypatch, "init")
    write(repo.root, ".context/rules/t.md", "---\nid: t\nenforce: {kind: grep, pattern: 'TODO', mode: trial}\n---\nNo TODOs.\n")
    run(repo, monkeypatch, "build")
    code, err, context = after_edit(repo, "x = 1  # TODO\n")
    assert (code, err) == (0, "") and "on trial" in context and "login.py:1: [t]" in context


def test_the_edit_hook_works_before_the_first_commit_and_outside_git(tmp_path, monkeypatch):
    for name, in_git in (("fresh", True), ("plain", False)):
        project = Project(tmp_path / name)
        project.root.mkdir()
        if in_git:
            git(project.root, "init", "-q")
        write(project.root, ".context/rules/t.md", "---\nid: t\nenforce: {kind: grep, pattern: 'TODO'}\n---\nNo TODOs.\n")
        assert not build_rules(project).errors
        assert after_edit(project, "x = 1  # TODO\n", "a.py")[0] == 2


def run_hook(repo, name, event):
    """Run a hook the way Claude Code does, and say which slow modules it loaded."""
    code = (
        "import sys; from tiffinai.main import main\n"
        "try: main()\n"
        "except SystemExit as e: print('exit', e.code, [m for m in ('tiffinai.cli', 'typer', 'yaml', 'tiffinai.history') if m in sys.modules], file=sys.stderr)"
    )
    cmd = [sys.executable, "-c", code, "hook", name]
    return subprocess.run(cmd, input=json.dumps(event), cwd=repo.root, capture_output=True, text=True, timeout=60)


def test_hooks_load_only_what_they_need(repo, monkeypatch):
    """Claude Code waits for a hook on every prompt and edit: loading the command line took most of that time."""
    run(repo, monkeypatch, "init")
    prompt = {"prompt": "fix the session timeout in the login flow", "cwd": str(repo.root)}
    done = run_hook(repo, "prompt", prompt)
    assert "Project core" in done.stdout and done.stderr.strip() == "exit 0 []"  # without a map, no history
    run(repo, monkeypatch, "settings", "map", "on")
    done = run_hook(repo, "prompt", prompt)
    assert "app/auth/session.py" in done.stdout and done.stderr.strip() == "exit 0 ['tiffinai.history']"
    done = run_hook(repo, "subagent-start", {"cwd": str(repo.root), "session_id": "s", "agent_id": "a", "agent_type": "general-purpose"})
    assert "Project core" in done.stdout and done.stderr.strip() == "exit 0 []"
    edit = {"tool_input": {"file_path": str(repo.root / "app/auth/login.py")}, "cwd": str(repo.root), "session_id": "s"}
    done = run_hook(repo, "post-edit", edit)
    assert done.stderr.strip() == "exit 0 []"  # no enforced rules, so there is nothing to check...
    assert "login.py" in (repo.cache_dir / "sessions" / "s.json").read_text()  # ...but the next map knows of the edit

    enable_sample(repo)
    run(repo, monkeypatch, "build")
    write(repo.root, "app/auth/login.py", "breakpoint()\n")
    done = run_hook(repo, "post-edit", edit)
    assert "example-no-breakpoints" in done.stderr and "exit 2" in done.stderr


def test_git_decides_what_a_project_is_until_it_is_set_up(repo, tmp_path, monkeypatch):
    asked = []
    real = subprocess.run
    monkeypatch.setattr("tiffinai.project.subprocess.run", lambda cmd, **kw: asked.append(cmd[1]) or real(cmd, **kw))
    inside = repo.root / "app" / "auth"
    assert Project.find(inside) == repo and asked  # git may refuse a folder it doesn't trust, so ask it
    run(repo, monkeypatch, "init")
    asked.clear()
    assert Project.find(inside) == repo and repo.is_git and not asked  # it agreed when the index was made
    nested = repo.root / "vendor" / "lib"
    nested.mkdir(parents=True)
    real(["git", "init", "-q"], cwd=nested, check=True)
    assert Project.find(nested).root == nested.resolve()  # a repo inside the project is its own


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
