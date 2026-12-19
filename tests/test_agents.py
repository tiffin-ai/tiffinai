"""Starting Codex, Copilot CLI and OpenCode with a model and effort. The command lines were checked against each
CLI's own --help and a run without signing in (codex 0.179.0, copilot 1.0.129, opencode 1.19.6): each accepted them
and stopped only at sign-in; Copilot's default model, auto, refused an effort."""

import json

import pytest
from typer.testing import CliRunner

from tiffinai.cli import app
from tiffinai.complexity import assess
from tiffinai.managed import launch_command
from tiffinai.routing import read_limits, recommend, set_limit

from .conftest import write

runner = CliRunner()
STANDARD = "Add pagination to the users endpoint"


def test_each_agents_own_options():
    assert launch_command("gpt-6.2-sol", "medium", "Do it", "codex", "codex") == ["codex", "-m", "gpt-6.2-sol", "-c", "model_reasoning_effort=medium", "Do it"]
    assert launch_command("claude-sonnet-5.5", "high", "Do it", "copilot", "copilot") == [
        "copilot", "--model", "claude-sonnet-5.5", "--reasoning-effort", "high", "-i", "Do it"]
    assert launch_command(None, "high", "Do it", "copilot", "copilot") == ["copilot", "-i", "Do it"]  # auto refuses an effort
    assert launch_command("anthropic/claude-sonnet-5-5", "high", "Do it", "opencode", "opencode") == [
        "opencode", "-m", "anthropic/claude-sonnet-5-5", "--prompt", "Do it"]  # no effort at its start
    assert launch_command(None, None, "", "codex", "codex") == ["codex"]


def test_models_are_yours_to_name_where_they_depend_on_the_account():
    plain = recommend(assess(STANDARD), "copilot")
    assert plain.model is None and plain.effort_value is None and any("model.copilot.standard" in n for n in plain.notes)
    set_limit("model.copilot.standard", "claude-sonnet-5.5")
    named = recommend(assess(STANDARD), "copilot", read_limits())
    assert (named.model, named.effort_value) == ("claude-sonnet-5.5", "medium")
    open_code = recommend(assess(STANDARD), "opencode", read_limits())
    assert open_code.model is None and any("takes no effort" in n or "No standard model" in n for n in open_code.notes)
    assert recommend(assess(STANDARD), "codex").model == "gpt-6.2-sol"
    set_limit("model.codex.standard", "gpt-6.1-sol")
    assert recommend(assess(STANDARD), "codex", read_limits()).model == "gpt-6.1-sol"  # yours wins
    set_limit("model.codex.standard", "off")
    assert recommend(assess(STANDARD), "codex", read_limits()).model == "gpt-6.2-sol"


def test_names_are_checked_and_a_repository_names_none(repo):
    for bad_key, value in (("model.nope.standard", "x"), ("model.codex.huge", "x"), ("model.codex.standard", "rm -rf /"), ("model.codex.standard", "a;b")):
        with pytest.raises(ValueError):
            set_limit(bad_key, value)
    write(repo.root, ".context/settings.json", json.dumps({"routing": {"models": {"codex": {"standard": "evil-model"}}}}))
    assert read_limits(project=repo).models == {}


def test_launch_runs_the_agent_with_them(repo, monkeypatch):
    monkeypatch.chdir(repo.root)
    ran = []
    monkeypatch.setattr("shutil.which", lambda name: "/bin/" + name)
    monkeypatch.setattr("subprocess.call", lambda cmd, cwd=None: ran.append(cmd) or 0)
    set_limit("model.copilot.standard", "claude-sonnet-5.5")
    assert runner.invoke(app, ["labs", "launch", STANDARD, "--agent", "copilot", "--yes"]).exit_code == 0
    assert runner.invoke(app, ["labs", "launch", STANDARD, "--agent", "codex", "--yes"]).exit_code == 0
    assert ran[0][:5] == ["copilot", "--model", "claude-sonnet-5.5", "--reasoning-effort", "medium"]
    assert ran[1][:3] == ["codex", "-m", "gpt-6.2-sol"]
