"""The Claude Code plugin in extensions/claude-code/: the hooks `init` writes, but never twice, never in a project
that doesn't use Tiffin AI, and never an error where `tiffinai` isn't installed."""

import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tiffinai import __version__
from tiffinai.doctor import integrations
from tiffinai.install import install_claude_hooks, install_mcp_config
from tiffinai.plugin import EVENTS, plugin_hook

from .conftest import write
from .test_mcp_server import Client

ROOT = Path(__file__).parent.parent
PLUGIN = ROOT / "extensions" / "claude-code"
GUARD = "command -v tiffinai >/dev/null 2>&1 || exit 0; "
HOOKS = json.loads((PLUGIN / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
RULE = "---\nid: no-todo\nscope: global\nenforce: {kind: grep, pattern: 'TODO', message: Finish it.}\n---\nLeave no TODOs behind.\n"
PROMPT = "add a page that lists the invoices"
NOTHING = (0, "", "")


def read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def said(command: list[str], folder: Path, text: str = "{}", **env) -> tuple[int, str, str]:
    """Run a command in a process of its own: how it ended, and what it wrote."""
    done = subprocess.run(command, input=text, cwd=folder, env={**os.environ, **env}, capture_output=True, text=True, encoding="utf-8", timeout=60)
    return done.returncode, done.stdout, done.stderr


@pytest.fixture(autouse=True)
def no_session(monkeypatch):
    """These tests may run inside Claude Code, which sets some of these itself."""
    for name in ("CLAUDE_PLUGIN_ROOT", "CLAUDE_PROJECT_DIR", "CLAUDE_CONFIG_DIR"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def hook(monkeypatch):
    """Runs one of the plugin's hooks: how it ended, and what it wrote."""

    def run(name: str, folder: Path, started_in: Path | None = None, **event) -> tuple[int, str, str]:
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(started_in or folder))
        event = {"cwd": str(folder), "session_id": "s", "hook_event_name": EVENTS[name], **event}
        out, err = io.StringIO(), io.StringIO()
        return plugin_hook(name, io.StringIO(json.dumps(event)), out, err), out.getvalue(), err.getvalue()

    return run


def written(root: Path) -> dict:
    """An edit that breaks the rule, as Claude Code reports it."""
    write(root, "app/new.py", "x = 1  # TODO\n")
    return {"tool_name": "Write", "tool_input": {"file_path": str(root / "app/new.py"), "content": "x = 1  # TODO\n"}}


def all_hooks(hook, root: Path) -> list[tuple[int, str, str]]:
    return [hook("prompt", root, prompt=PROMPT), hook("post-edit", root, **written(root)),
            hook("subagent-start", root, agent_id="a", agent_type="general-purpose"), hook("stop", root)]


@pytest.fixture
def ruled(repo):
    write(repo.root, ".context/rules/no-todo.md", RULE)
    write(repo.root, ".context/rules/short.md", "---\nid: short\nscope: global\n---\nKeep pages short.\n")
    return repo


def test_the_plugin_has_the_hooks_and_the_server_that_init_writes(repo):
    """The server's command has to be the same to the letter: Claude Code then connects only one of the two. It can't be
    `uvx tiffinboxai==<version>` either, which the plugin directory refuses."""
    install_claude_hooks(repo)
    install_mcp_config(repo)
    expected = read(repo.root / ".claude/settings.json")["hooks"]
    for entries in expected.values():
        for h in entries[0]["hooks"]:
            h["command"] = GUARD + h["command"].replace("tiffinai hook ", "tiffinai hook plugin-")
    assert HOOKS == expected
    assert read(PLUGIN / ".mcp.json") == read(repo.root / ".mcp.json")


def test_the_marketplace_offers_this_version_of_the_plugin():
    (entry,) = read(ROOT / ".claude-plugin" / "marketplace.json")["plugins"]
    manifest = read(PLUGIN / ".claude-plugin" / "plugin.json")
    assert (ROOT / entry["source"]).resolve() == PLUGIN and entry["name"] == manifest["name"] == "tiffinai"
    assert manifest["version"] == __version__ and "version" not in entry  # two versions could differ
    assert (PLUGIN / manifest["icon"]).is_file()


def test_the_plugin_sends_rules_and_checks_edits(ruled):
    """The whole way: the command in hooks.json, less the part that looks for it."""
    def run(event: str, **more):
        command = HOOKS[event][0]["hooks"][0]["command"].removeprefix(GUARD).split()
        assert command.pop(0) == "tiffinai"
        text = json.dumps({"cwd": str(ruled.root), "session_id": "s", "hook_event_name": event, **more})
        return said([sys.executable, "-m", "tiffinai", *command], ruled.root, text, CLAUDE_PROJECT_DIR=str(ruled.root))

    code, out, _ = run("UserPromptSubmit", prompt=PROMPT)
    assert code == 0 and "Keep pages short" in out
    code, _, err = run("PostToolUse", **written(ruled.root))
    assert code == 2 and "new.py:1: [no-todo] Finish it." in err


@pytest.mark.parametrize("command", [None, "uvx tiffinboxai hook {}", '"C:\\Program Files\\tiffinai.exe" hook {}'])
def test_a_hook_the_project_has_does_not_run_twice(ruled, hook, command):
    assert NOTHING not in all_hooks(hook, ruled.root)[:3]
    install_claude_hooks(ruled)
    settings = ruled.root / ".claude/settings.json"
    if command:  # set up by hand
        data = read(settings)
        for event, name in ((event, name) for name, event in EVENTS.items()):
            data["hooks"][event][0]["hooks"][0]["command"] = command.format(name)
        settings.write_text(json.dumps(data), encoding="utf-8")
    shutil.rmtree(ruled.cache_dir)  # what was sent before counts for nothing now
    assert all_hooks(hook, ruled.root) == [NOTHING] * 4 and not ruled.cache_dir.exists()


def test_only_the_hooks_the_project_has_are_left_to_it(ruled, hook):
    """`init` of an older version wrote fewer of them, and the files of other tools have none of ours."""
    write(ruled.root, ".claude/settings.json", json.dumps({"hooks": {
        "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "tiffinai hook prompt"}]}],
        "PostToolUse": [{"matcher": "Edit", "hooks": [{"type": "command", "command": "ruff", "args": ["check"]}, {"type": "prompt", "prompt": "?"}]}],
    }}))
    assert hook("prompt", ruled.root, prompt=PROMPT) == NOTHING
    assert hook("post-edit", ruled.root, **written(ruled.root))[0] == 2


def test_the_settings_that_count_are_those_claude_code_reads(ruled, hook, own_home):
    """It reads the folder the session started in, not those above, and the user's own."""
    install_claude_hooks(ruled)
    edit = written(ruled.root)
    assert hook("post-edit", ruled.root, started_in=ruled.root / "app", **edit)[0] == 2  # the project's hooks don't run there
    shutil.copytree(ruled.root / ".claude", own_home / ".claude")
    assert hook("post-edit", ruled.root, started_in=ruled.root / "app", **edit) == NOTHING


def test_settings_that_cannot_be_read_stop_nothing(ruled, hook):
    for text in ("{", "[]", '{"hooks": []}', '{"hooks": {"PostToolUse": 3}}'):
        write(ruled.root, ".claude/settings.json", text)
        assert hook("post-edit", ruled.root, **written(ruled.root))[0] == 2


@pytest.mark.parametrize("indexed", [False, True])
def test_nothing_happens_in_a_project_without_context(repo, hook, indexed):
    write(repo.root, "CLAUDE.md", "# App\n\n## Style\n\nKeep functions short.\n")
    if indexed:  # an index alone, as `tiffinai labs learn` leaves behind
        write(repo.root, ".tiffinai/index.db", "")
    before = sorted(p for p in repo.root.rglob("*") if ".git" not in p.parts)
    assert all_hooks(hook, repo.root) == [NOTHING] * 4
    assert sorted(p for p in repo.root.rglob("*") if ".git" not in p.parts and p.name != "new.py") == before


def test_a_broken_event_never_breaks_the_session(ruled, monkeypatch):
    monkeypatch.chdir(ruled.root)
    for name in EVENTS:
        for text in ("", "not json", "[]", '{"cwd": 3}'):
            out, err = io.StringIO(), io.StringIO()
            assert (plugin_hook(name, io.StringIO(text), out, err), out.getvalue(), err.getvalue()) == NOTHING


def shell() -> str | None:
    """What Claude Code runs a hook's line with: sh, and on Windows Git Bash."""
    if os.name != "nt":
        return shutil.which("sh")
    git = shutil.which("git")
    found = [p / "bin" / "bash.exe" for p in Path(git).resolve().parents] if git else []
    return next((str(p) for p in found if p.is_file()), None)


@pytest.mark.skipif(not shell(), reason="needs sh, or Git Bash on Windows")
@pytest.mark.parametrize("event", HOOKS)
def test_without_tiffinai_the_hooks_do_nothing(event, tmp_path):
    line = HOOKS[event][0]["hooks"][0]["command"]
    assert said([shell(), "-c", line], tmp_path, PATH=str(tmp_path)) == NOTHING


@pytest.mark.skipif(not shell(), reason="needs sh, or Git Bash on Windows")
def test_with_tiffinai_the_hooks_pass_on_its_answer(tmp_path):
    """Exit 2 is how a broken rule reaches Claude."""
    write(tmp_path, "tiffinai", "#!/bin/sh\necho \"$@\" >&2\nexit 2\n")
    (tmp_path / "tiffinai").chmod(0o755)
    line = HOOKS["Stop"][0]["hooks"][0]["command"]
    assert said([shell(), "-c", line], tmp_path, PATH=str(tmp_path) + os.pathsep + os.environ["PATH"]) == (2, "", "hook plugin-stop\n")


def test_the_plugins_server_offers_nothing_in_a_project_without_context(repo, tmp_path, monkeypatch):
    """The plugin starts it in every project. Started any other way it always lists its tools, as registries expect."""
    write(tmp_path / "ruled", ".context/rules/no-todo.md", RULE)
    elsewhere = Client(repo.root)
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(PLUGIN))
    clients = [(elsewhere, True), (Client(repo.root), False), (Client(tmp_path / "ruled"), True)]  # all start at once
    try:
        for client, offers in clients:
            about = client.request("initialize", protocolVersion="2025-03-26", capabilities={}, clientInfo={"name": "test", "version": "0"})
            client._send({"method": "notifications/initialized"})
            assert bool(client.request("tools/list")["tools"]) == bool(about.get("instructions")) == offers
    finally:
        for client, _ in clients:
            client.proc.kill()


def test_doctor_knows_the_plugin(repo, own_home):
    write(own_home, ".claude/settings.json", json.dumps({"enabledPlugins": {"tiffinai@tiffin-ai": True, "other@tiffin-ai": True}}))
    found = {item.label: (item.status, item.detail) for item in integrations(repo).items}
    assert found["Claude Code hooks"] == ("ok", "run by the Claude Code plugin")
    assert found["MCP server (Claude Code)"] == ("ok", "started by the Claude Code plugin")
    write(own_home, ".claude/settings.json", json.dumps({"enabledPlugins": {"tiffinai@tiffin-ai": False}}))
    assert {item.label: item.status for item in integrations(repo).items}["Claude Code hooks"] == "note"
