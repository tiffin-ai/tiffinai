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
    assert ok["protocolVersion"] == "1.1" and "check/file" in ok["methods"]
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


def test_looking_leaves_nothing_in_the_project(repo):
    """Everything an editor asks to show something, in a project where `init` never ran: git doesn't ignore .tiffinai/
    there yet, so an index would turn up as a new file."""
    write(repo.root, ".context/rules/todo.md", "---\nid: no-todo\npaths: ['app/**']\nwhy: x\nenforce: {kind: grep, pattern: 'TODO', message: 'No.'}\n---\nNo TODOs.\n")
    c = Client(repo)
    c.call("initialize", {})
    before = sorted(p for p in repo.root.rglob("*") if ".git" not in p.parts)
    params = {
        "check/file": {"path": "app/auth/login.py"}, "rules/read": {"source": ".context/rules/todo.md"}, "rules/forFile": {"path": "app/auth/login.py"},
        "rules/draft": {"literal": "x()", "message": "m", "why": "w"}, "rules/mode": {"source": ".context/rules/todo.md", "mode": "trial"}, "rules/replay": {"id": "no-todo"},
        "context/preview": {"task": "fix the session timeout in login"}, "route/recommend": {"task": "fix the session timeout in login"}, "suggest/test": {"text": "{}"},
    }
    writes = ("rules/save", "suggest/add", "rules/validate")  # the last one builds the index, as `tiffinai build`
    for method in c.engine.methods:
        if not method.startswith("session/") and method not in ("initialize", "shutdown", *writes):
            assert c.call(method, params.get(method, {}))["id"] == c.n
            assert sorted(p for p in repo.root.rglob("*") if ".git" not in p.parts) == before, method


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


def test_a_second_try_can_be_stopped_too(repo):
    """While it runs, the engine must go on reading: `$/cancel` could not reach it otherwise."""
    import threading

    going, stop = threading.Event(), threading.Event()
    first, _calls = fake_claude()

    def run(cmd, cwd):
        yield from first(cmd, cwd)
        if len(_calls) > 1:
            going.set()
            stop.wait(10)

    c = Client(repo, runner=run)
    c.call("initialize", {})
    key = c.call("session/start", {"auto": True})["result"]["session"]

    def answer(n):
        for _ in range(500):
            if found := next((m for m in c.messages() if m.get("id") == n), None):
                return found
            time.sleep(0.02)
        raise AssertionError(f"no answer to {n}")

    c.call("session/send", {"session": key, "prompt": "Fix README typo"})
    assert "result" in answer(c.n)
    c.call("session/escalate", {"session": key})
    asked = c.n
    assert going.wait(10)  # it runs, and the call above came back already
    c.call("$/cancel", {"id": asked})
    stop.set()
    assert answer(asked)["error"]["code"] == -32004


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


def test_it_starts_without_the_command_line(repo):
    """An editor waits for it when it opens a project: loading every command takes several times longer."""
    code = "import sys; sys.argv = ['tiffinai', 'labs', 'engine']; from tiffinai.main import main; main(); print('typer' in sys.modules, file=sys.stderr)"
    done = subprocess.run([sys.executable, "-c", code], input='{"jsonrpc": "2.0", "id": 1, "method": "initialize"}\n', capture_output=True, encoding="utf-8", cwd=repo.root, timeout=120)
    assert json.loads(done.stdout)["result"]["protocolVersion"] == "1.1" and done.stderr.strip() == "False"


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


def test_no_message_ends_the_engine(repo):
    """One bad line from a client, and the editor would lose every answer after it."""
    c = Client(repo)
    c.call("initialize", {})
    for raw in (
        '{"jsonrpc":"2.0","id":5,"method":"x","params":' + "[" * 100_000 + "]" * 100_000 + "}",
        '{"jsonrpc":"2.0","method":"$/cancel","params":[5]}', '{"jsonrpc":"2.0","method":"$/cancel","params":{"id":{}}}',
        '{"jsonrpc":"2.0","id":5,"method":"a\\ud800"}', '{"jsonrpc":"2.0","id":"\\ud800","method":"project/info"}',
    ):
        c.call("x", raw=raw)
        c.out.getvalue().encode("utf-8")  # what went out can be written
        assert c.call("project/info")["result"]["root"] == str(repo.root), raw[:60]


def test_without_git_it_says_so(repo, monkeypatch):
    monkeypatch.setenv("PATH", "")
    c = Client(repo)
    c.call("initialize", {})
    assert c.call("project/info")["result"]["git"] is None
    said = c.call("check/file", {"path": "app/auth/login.py"})["result"]
    assert said["outcome"] == "not_checked" and "Git was not found on the PATH" in said["note"]
    assert "Git was not found" in c.call("rules/draft", {"literal": "x()", "message": "m", "why": "w"})["error"]["message"]


def test_a_session_knows_the_files_a_task_names(repo):
    """The editor shows the advice of route/recommend, and the session must not go for a cheaper model than that."""
    write(repo.root, ".context/settings.json", '{"routing": {"protected_paths": ["infra/**"]}}')
    write(repo.root, "infra/main.tf", "x = 1\n")
    run, calls = fake_claude()
    c = Client(repo, runner=run)
    c.call("initialize", {})
    task = "Fix the typo in infra/main.tf"
    assert c.call("route/recommend", {"task": task, "map": False})["result"]["recommended"]["keeps_selection"]
    key = c.call("session/start", {"auto": True})["result"]["session"]
    c.call("session/send", {"session": key, "prompt": task})
    asked = c.n
    for _ in range(200):
        if any(m.get("id") == asked for m in c.messages()):
            break
        time.sleep(0.02)
    assert next(m for m in c.messages() if m.get("id") == asked)["result"]["requested_model"] is None and "--model" not in calls[0]
