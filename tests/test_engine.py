"""`tiffinai labs engine`: the protocol an editor speaks to Tiffin AI."""

import io
import json
import subprocess
import sys
import time

from typer.testing import CliRunner

from tiffinai.cli import app
from tiffinai.engine import MAX_MESSAGE, Engine

from .conftest import write
from .test_managed import fake_claude

runner = CliRunner()


class Client:
    def __init__(self, project, runner=None):
        self.out = io.StringIO()
        self.engine = Engine(project, self.out, io.StringIO(), runner=runner)
        self.n = 0

    def call(self, method, params=None, raw=None):
        self.n += 1
        line = raw if raw is not None else json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method, **({"params": params} if params is not None else {})})
        self.engine.handle(line)
        return self.last()

    def messages(self):
        return [json.loads(line) for line in self.out.getvalue().splitlines()]

    def last(self):
        return self.messages()[-1] if self.out.getvalue() else None


def test_it_starts_with_a_handshake(repo):
    c = Client(repo)
    assert c.call("project/info")["error"]["code"] == -32001
    assert c.call("initialize", {"protocolVersion": "2.0"})["error"]["code"] == -32003  # another major version
    ok = c.call("initialize", {"protocolVersion": "1.3"})["result"]
    assert ok["protocolVersion"] == "1.0" and "check/file" in ok["methods"]
    assert c.call("no/such")["error"]["code"] == -32601
    assert c.call("x", raw="{not json")["error"]["code"] == -32700
    assert c.call("x", raw=json.dumps({"id": 9, "method": "project/info"}))["error"]["code"] == -32600  # no "jsonrpc"
    assert c.call("project/info", [1])["error"]["code"] == -32602
    big = json.dumps({"jsonrpc": "2.0", "id": 77, "method": "route/recommend", "params": {"task": "x" * MAX_MESSAGE}})
    assert c.call("x", raw=big) == {"jsonrpc": "2.0", "id": 77, "error": {"code": -32002, "message": f"Messages are at most {MAX_MESSAGE} bytes."}}


def test_answers_come_from_the_same_code_as_the_cli(repo, monkeypatch):
    monkeypatch.chdir(repo.root)
    assert runner.invoke(app, ["init"]).exit_code == 0
    write(repo.root, ".context/rules/todo.md", "---\nid: no-todo\npaths: ['app/**']\nenforce: {kind: grep, pattern: 'TODO'}\nwhy: Track work in issues.\n---\nNo TODOs.\n")
    write(repo.root, ".context/rules/style.md", "---\nid: auth-style\npaths: ['app/auth/**']\n---\nKeep auth helpers pure.\n")
    c = Client(repo)
    c.call("initialize", {})
    rules = c.call("rules/list")["result"]
    modes = {r["id"]: r["mode"] for r in rules["rules"]}
    assert modes["no-todo"] == "block" and modes["auth-style"] is None
    write(repo.root, "app/auth/login.py", "def login_user(name):\n    return name  # TODO\n")
    found = c.call("check/file", {"path": str(repo.root / "app/auth/login.py")})["result"]
    assert [(v["rule_id"], v["line"]) for v in found["violations"]] == [("no-todo", 2)] and found["violations"][0]["why"]
    preview = c.call("context/preview", {"task": "fix the session timeout in app/auth/login.py"})["result"]
    assert preview["delivery"] == "legacy" and preview["budget"] == 1500 and preview["tokens"] >= 0
    route = c.call("route/recommend", {"task": "Modify payment authorization", "map": False})["result"]
    assert route["complexity"]["tier"] == "critical" and route["recommended"]["keeps_selection"]
    assert c.call("rules/validate")["result"]["errors"] == []
    assert isinstance(c.call("providers/list")["result"], list)


def test_a_session_streams_and_can_be_closed(repo):
    run, calls = fake_claude()
    c = Client(repo, runner=run)
    c.call("initialize", {})
    key = c.call("session/start", {"auto": True})["result"]["session"]
    c.call("session/send", {"session": key, "prompt": "Fix README typo"})
    for _ in range(100):  # it answers from its own thread
        if any(m.get("id") == c.n for m in c.messages()):
            break
        time.sleep(0.02)
    events = [m for m in c.messages() if m.get("method") == "session/event"]
    answer = next(m for m in c.messages() if m.get("id") == c.n)["result"]
    assert [e["params"]["text"] for e in events] == ["answer 1", "[Read]"]
    assert answer["observed_model"] == "claude-haiku-5-5" and answer["model_confirmed"] and answer["spent"] == 0.01
    assert c.call("session/send", {"session": "nope", "prompt": "x"}) is not None
    assert c.call("session/close", {"session": key})["result"] == {"resume": "s-1"}


def test_the_command_speaks_utf8_lines(repo, monkeypatch):
    monkeypatch.chdir(repo.root)
    lines = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "1.0"}},
        {"jsonrpc": "2.0", "id": 2, "method": "route/recommend", "params": {"task": "Corrige la faute d'orthographe — café", "map": False}},
        {"jsonrpc": "2.0", "id": 3, "method": "shutdown"},
    ]
    done = subprocess.run([sys.executable, "-m", "tiffinai", "labs", "engine"], input="\n".join(json.dumps(m, ensure_ascii=False) for m in lines) + "\n",
                          capture_output=True, encoding="utf-8", cwd=repo.root, timeout=120)
    answers = [json.loads(line) for line in done.stdout.splitlines()]
    assert [a["id"] for a in answers] == [1, 2, 3] and "result" in answers[1]


def test_rules_from_an_editor_selection(repo, monkeypatch):
    monkeypatch.chdir(repo.root)
    assert runner.invoke(app, ["init"]).exit_code == 0
    c = Client(repo)
    c.call("initialize", {})
    asked = {"literal": "datetime.now()", "instead": "clock.now()", "message": "Use clock.now().", "why": "Tests freeze the clock.", "paths": ["app/**/*.py"]}
    draft = c.call("rules/draft", asked)["result"]
    assert draft["ok"] and draft["path"] == ".context/rules/use-clock-now.md" and "mode: trial" in draft["text"]
    assert "datetime" in draft["text"] and "(?<![\\w.])" in draft["text"]  # matched as a whole name
    assert not (repo.root / draft["path"]).exists()  # a draft writes nothing
    assert c.call("rules/save", asked)["result"] == {"ok": True, "path": ".context/rules/use-clock-now.md"}
    again = c.call("rules/save", asked)["result"]
    assert again["ok"] is False and "already exists" in again["error"]  # never over a file
    assert c.call("rules/draft", {"literal": "x", "message": "m"})["result"]["ok"] is False  # no why
