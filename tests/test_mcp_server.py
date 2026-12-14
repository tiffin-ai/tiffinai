"""The MCP server, run the way Claude Code runs it: its own process, speaking JSON-RPC over stdio.

The messages are written by hand rather than with the SDK's client, whose API differs between
mcp 1.x and 2.x. Every wait has a timeout, so a server that hangs fails the test.
"""

import json
import queue
import runpy
import subprocess
import sys
import threading
import types

import pytest

from tiffinai.compile import build_rules
from tiffinai.history import learn
from tiffinai.index import Index
from tiffinai.settings import set_map_with_prompts

from .conftest import write

TIMEOUT = 30


class Client:
    def __init__(self, root):
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "tiffinai", "serve"],
            cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8",
        )
        self.lines: queue.Queue = queue.Queue()
        self.last_id = 0
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            self.lines.put(line)
        self.lines.put(None)  # the server exited

    def _send(self, message):
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        self.proc.stdin.flush()

    def request(self, method, **params):
        self.last_id += 1
        self._send({"id": self.last_id, "method": method, "params": params})
        while True:
            try:
                line = self.lines.get(timeout=TIMEOUT)
            except queue.Empty:
                pytest.fail(f"the server did not answer {method} within {TIMEOUT}s")
            if line is None:
                pytest.fail(f"the server exited instead of answering {method}")
            message = json.loads(line)
            if message.get("id") == self.last_id:
                assert "error" not in message, message
                return message["result"]

    def start(self):
        result = self.request(
            "initialize", protocolVersion="2025-06-18", capabilities={}, clientInfo={"name": "test", "version": "0"}
        )
        self._send({"method": "notifications/initialized"})
        return result

    def call(self, tool, **arguments):
        result = self.request("tools/call", name=tool, arguments=arguments)
        assert not result.get("isError"), result
        return result["content"][0]["text"]


@pytest.fixture
def client(repo):
    write(repo.root, ".context/core.md", "# Project core\n")
    assert not build_rules(repo).errors
    with Index(repo.db_path) as index:
        learn(repo, index)
    client = Client(repo.root)
    yield client
    client.proc.kill()
    client.proc.wait()


def test_server_starts_and_answers(client):
    started = client.start()
    assert started["serverInfo"]["name"] == "tiffinai"
    assert "don't call get_context for them" in started["instructions"]  # the hooks send the rules
    tools = {t["name"] for t in client.request("tools/list")["tools"]}
    assert tools == {"get_context", "map_files", "expand", "search", "check"}
    assert "check" not in started["instructions"]  # recommended only when there's something to enforce
    context = client.call("get_context", task="fix the session timeout in the login flow")
    assert "Project core" in context and "app/auth/session.py" in context
    core = client.request("resources/read", uri="context://core")["contents"][0]["text"]
    assert core == "# Project core\n"


def test_with_the_map_on_agents_are_told_that_prompts_have_it(client, repo):
    set_map_with_prompts(repo, True)
    server = Client(repo.root)
    try:
        assert '"Context from Tiffin AI" section already has' in server.start()["instructions"]  # so it isn't fetched twice
        assert "app/auth/session.py" in server.call("map_files", task="fix the session timeout in the login flow")
    finally:
        server.proc.kill()
        server.proc.wait()
    assert "app/auth/session.py" in (client.start() and client.call("map_files", task="fix the session timeout in the login flow"))


def test_check_is_offered_when_there_are_rules_to_enforce(client, repo):
    write(repo.root, ".context/rules/no-print.md", "---\nid: no-print\nenforce: {kind: grep, pattern: 'print'}\n---\nNo print.\n")
    write(repo.root, "app/auth/login.py", "print('x')\n")
    assert not build_rules(repo).errors
    server = Client(repo.root)
    try:
        assert "Call check before you finish" in server.start()["instructions"]
        assert "check" in {t["name"] for t in server.request("tools/list")["tools"]}
        assert "app/auth/login.py:1: [no-print]" in server.call("check", files=["app/auth/login.py"])
        assert "1 problem to fix" in server.call("check")
        assert "Nothing was checked" in server.call("check", files=["README.md"])
    finally:
        server.proc.kill()
        server.proc.wait()


def test_running_server_uses_worktree_rules_and_loads_history_only_for_maps(repo):
    path = ".context/rules/temperature.md"
    write(repo.root, path, "Remember the temperature calibration.\n")
    server = Client(repo.root)
    try:
        server.start()
        assert "calibration" in server.call("search", query="calibration")
        with Index(repo.db_path) as index:
            assert index.commit_count() == 0
        write(repo.root, path, "---\ntags: 5\n---\nShould never be sent.\n")
        first = server.call("expand", chunk_id="temperature")
        assert "was not checked" in first and "temperature.md" in first and "Should never" not in first
        assert "was not checked" not in server.call("expand", chunk_id="temperature")

        write(repo.root, ".context/core.md", "# New core\n")
        assert server.request("resources/read", uri="context://core")["contents"][0]["text"] == "# New core\n"
        write(repo.root, path, "---\nenforce: {kind: grep, pattern: 'print'}\n---\nUse logging.\n")
        write(repo.root, "app/auth/login.py", "print('test')\n")
        assert "[temperature]" in server.call("check", files=["app/auth/login.py"])
        (repo.root / path).unlink()
        assert "Nothing was checked" in server.call("check", files=["app/auth/login.py"])
        server.call("map_files", task="fix the session timeout in the login flow")
        with Index(repo.db_path) as index:
            assert index.commit_count() == 5
    finally:
        server.proc.kill()
        server.proc.wait()


def run_with_open_stdin(root, code):
    """Run ``code`` in a process whose stdin is a pipe that stays open and silent, like the server's
    between messages. (Not in pytest's own process: its stdin is already empty.)"""
    proc = subprocess.Popen(
        [sys.executable, "-c", code], cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8"
    )
    try:
        # Not communicate(): that would close the pipe, and the wait we are testing for would end.
        proc.wait(timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        pytest.fail("a command waited on the server's stdin")
    finally:
        proc.kill()
    return proc.stdout.read().strip()


def test_git_does_not_read_the_servers_stdin(repo):
    code = "from tiffinai.project import Project, run_git; print(run_git(Project.find().root, 'hash-object', '--stdin'))"
    assert run_with_open_stdin(repo.root, code).startswith("e69de29")  # git's hash of empty input


def test_rule_commands_do_not_read_the_servers_stdin(repo):
    read_all = f'"{sys.executable}" -c "import sys; sys.exit(len(sys.stdin.read()))"'  # as some linters do
    code = (
        "from tiffinai.changes import whole_file; from tiffinai.checks import check; from tiffinai.chunk import Chunk; "
        "from tiffinai.project import Project; p = Project.find(); "
        f"rule = Chunk('r', 'Read stdin.', 'r.md', enforce={{'kind': 'script', 'cmd': {read_all!r}}}); "
        "print(check(p, [rule], [whole_file(p, 'README.md')], lambda _rule: True).violations)"
    )
    assert run_with_open_stdin(repo.root, code) == "[]"


def test_server_works_with_mcp_1(monkeypatch):
    """mcp 1.x has no MCPServer, only FastMCP. The lock file installs 2.x, so stand in for 1.x here."""
    old_sdk = types.ModuleType("mcp.server.fastmcp")
    old_sdk.FastMCP = object()
    monkeypatch.setitem(sys.modules, "mcp.server.mcpserver", None)  # importing it raises ImportError
    monkeypatch.setitem(sys.modules, "mcp.server.fastmcp", old_sdk)
    monkeypatch.delitem(sys.modules, "tiffinai.mcp_server", raising=False)  # another test may have loaded it
    assert runpy.run_module("tiffinai.mcp_server")["FastMCP"] is old_sdk.FastMCP


import pytest as _pytest  # noqa: E402

pytestmark = _pytest.mark.slow  # starts programs or runs whole evals: skipped by `pytest -m "not slow"`
