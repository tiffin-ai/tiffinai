import csv
import http.client
import io
import json
import threading
import time
from datetime import date, datetime, timedelta, timezone

import pytest
from typer.testing import CliRunner

from tiffinai import dashboard, outcome, rework
from tiffinai.chunk import load_chunks
from tiffinai.cli import app
from tiffinai.compile import build_rules
from tiffinai.dashboard import ApiError, Observatory, UsageCache, make_server, project_id
from tiffinai.overhead import expected
from tiffinai.report import analyse_all, claude_projects
from tiffinai.settings import counting

from .conftest import write
from .test_outcome import add_context_files, fake_agent, limited_after
from .test_rework import edit

TOKEN = "test-token"


def stamp(days_ago: int) -> str:
    noon = datetime.now().astimezone().replace(hour=12, minute=0, second=0, microsecond=0) - timedelta(days=days_ago)
    return noon.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def session(cwd, days_ago: int, tokens: int, message: str, with_map: bool = False) -> list[dict]:
    """One prompt that led to a search and an edit, answered in one model turn."""
    hook = [{"type": "attachment", "timestamp": stamp(days_ago), "content": "Context from Tiffin AI:\n\nFiles most likely to matter for this task: app.py"}] if with_map else []
    return [
        {"type": "user", "cwd": str(cwd), "timestamp": stamp(days_ago), "message": {"content": "please fix the login"}},
        *hook,
        {"type": "assistant", "timestamp": stamp(days_ago), "message": {
            "id": message, "model": "claude-x", "usage": {"cache_read_input_tokens": tokens, "output_tokens": 10},
            "content": [{"type": "tool_use", "id": message + "t", "name": "Grep", "input": {}},
                        {"type": "tool_use", "id": message + "e", "name": "Edit", "input": {}}]}},
        {"type": "user", "timestamp": stamp(days_ago), "message": {"content": [
            {"type": "tool_result", "tool_use_id": message + "t", "content": "x" * 400}]}},
    ]


def add_transcript(home, name: str, *sessions: list[dict]):
    path = home / ".claude" / "projects" / name / "s1.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(line) for s in sessions for line in s) + "\n", encoding="utf-8")
    return path


@pytest.fixture
def home(tmp_path, repo):
    home = tmp_path / "home"
    add_transcript(home, "app", session(repo.root, 40, 5000, "old"), session(repo.root, 1, 1000, "new", with_map=True))
    copy = tmp_path / "tiffinai-eval-abc" / "copy"
    copy.mkdir(parents=True)
    add_transcript(home, "eval-copy", session(copy, 1, 7, "copy"))
    add_transcript(home, "gone", session(tmp_path / "deleted", 1, 7, "gone"))
    return home


class Client:
    def __init__(self, observatory):
        self.server = make_server(observatory, 0, TOKEN)
        self.host = f"127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def send(self, path, body=None, token=TOKEN, host=None):
        conn = http.client.HTTPConnection(self.host, timeout=30)
        headers = {"Host": host or self.host, **({"X-Tiffinai-Token": token} if token else {})}
        conn.request("POST" if body is not None else "GET", path, None if body is None else json.dumps(body), headers)
        res = conn.getresponse()
        text = res.read().decode("utf-8")
        conn.close()
        return res, text

    def json(self, path, body=None, status=200):
        res, text = self.send(path, body)
        assert res.status == status, text
        return json.loads(text)


@pytest.fixture
def client(repo, home, monkeypatch):
    monkeypatch.setattr(outcome, "find_claude", lambda name: name)
    client = Client(Observatory(repo, home=home, runner=fake_agent()))
    yield client
    client.server.shutdown()
    client.server.server_close()


def wait_for_job(client) -> dict:
    for _ in range(600):
        job = client.json("/api/status")["job"]
        if job and job["state"] in ("done", "failed"):
            return job
        time.sleep(0.1)
    pytest.fail("the experiment did not finish")


CONFIG = {"conditions": ["full", "tiffin"], "n": 2, "repeats": 1, "max_turns": 10, "timeout_min": 5, "model": ""}


def test_other_sites_cannot_use_the_api(client):
    res, text = client.send("/", token=None)
    assert res.status == 200 and "Observatory" in text and TOKEN not in text  # the page itself holds no data
    assert "default-src 'none'" in res.headers["Content-Security-Policy"]
    for path, body in (("/api/overview", None), ("/api/start", CONFIG)):
        assert client.send(path, body, token=None)[0].status == 401
        assert client.send(path, body, token="wrong")[0].status == 401
        # A site that points its own name at 127.0.0.1 sends that name as the Host.
        assert client.send(path, body, host="evil.example")[0].status == 403
    assert client.server.server_address[0] == "127.0.0.1"
    assert client.json("/api/status")["job"] is None  # and nothing was started


def test_usage_matches_the_report_command(client, home, repo):
    folders = claude_projects(home)
    assert {f.started_in.name for f in folders} == {"app", "deleted"}  # not the eval's private copy
    projects = client.json("/api/projects")["projects"]
    assert [p["name"] for p in projects] == ["app"]  # nor a folder that no longer exists
    key = projects[0]["id"]

    mine = [f for f in folders if f.started_in == repo.root]
    usage = client.json(f"/api/usage?project={key}&days=all")
    assert usage == analyse_all(mine).to_dict()
    assert usage["total_tokens"] == 6020 and usage["models"] == [{"model": "claude-x", "tokens": 6020}]
    assert usage["prompts"] == 2 and usage["prompts_with_map"] == 1
    assert usage["with_map"]["tokens_before_edit"] == 1010 and usage["without_map"]["searches_before_edit"] == 1
    assert usage["tools"][0] == {"tool": "Grep", "calls": 2, "tokens": 200}

    week = client.json(f"/api/usage?project={key}&days=7")
    assert week["total_tokens"] == 1010 and week["prompts"] == 1 and week["without_map"]["prompts"] == 0
    assert [d["day"] for d in week["days"]] == [(date.today() - timedelta(days=1)).isoformat()]
    overview = client.json("/api/overview?days=7")
    assert overview["totals"]["total_tokens"] == overview["projects"][0]["total_tokens"] == 1010
    client.json("/api/usage?days=soon", status=400)
    client.json("/api/usage?project=nope", status=404)


def test_transcripts_are_read_once_until_they_change(home, tmp_path, monkeypatch):
    cache, path = UsageCache(tmp_path / "cache.db"), home / ".claude" / "projects" / "app" / "s1.jsonl"
    first = cache.read(path)
    assert cache.read(path) is first and cache.new == 1
    again = UsageCache(tmp_path / "cache.db")  # a restarted dashboard
    assert again.read(path).to_dict() == first.to_dict() and again.new == 0
    with path.open("a") as fh:
        fh.write(json.dumps(session(tmp_path, 0, 99, "more")[1]) + "\n")
    assert again.read(path).usage["cache_read_input_tokens"] == 6099 and again.new == 1
    stored = (tmp_path / "cache.db").read_bytes()
    assert b"please fix the login" not in stored  # counts only: never what you typed
    monkeypatch.setattr(dashboard, "FORMAT", 999)
    UsageCache(tmp_path / "cache.db").read(path)  # an older format is read again, not misread


def test_the_rules_at_work_from_the_page(client, repo, home):
    write(repo.root, ".context/core.md", "Use pytest.\n")
    write(repo.root, ".context/rules/old.md", "---\nid: no-old-login\npaths: ['app/**']\nenforce: {kind: grep, pattern: 'old_login'}\n---\nx\n")
    write(repo.root, ".context/rules/taste.md", "---\nid: taste\n---\nKeep it clean.\n")
    assert not build_rules(repo).errors
    key = project_id(repo.root)
    empty = client.json("/api/rework")
    assert empty["project"] == key and empty["report"]["block"]["rules"] == [] and not empty["projects"][0]["has_numbers"]
    edit(repo, "old_login()\n")
    shown = client.json(f"/api/rework?project={key}&days=7")
    assert shown["report"] == rework.load(repo, shown["report"]["since"], True, load_chunks(repo.context_dir, repo.root)[0]).to_dict()
    assert shown["report"]["block"]["total"]["problems"] == 1 and shown["report"]["text_only"] == ["taste"]
    assert client.json(f"/api/rework/stored?project={key}") == json.loads(json.dumps(rework.stored(repo)))
    assert client.json(f"/api/overhead?project={key}") == json.loads(json.dumps(expected(repo)))

    assert client.json("/api/rework/counting", {"on": False}) == {"counting": False}
    assert not counting(home) and client.json("/api/rework")["counting"] is False
    client.json("/api/rework/counting", {"on": "no"}, status=400)
    client.json("/api/rework/delete", {"project": "nope"}, status=404)
    assert client.send("/api/rework/delete", {"project": key}, token="wrong")[0].status == 401
    assert rework.db_path(repo).exists()
    assert client.json("/api/rework/delete", {"project": key}) == {"deleted": True} and not rework.db_path(repo).exists()


def test_run_an_experiment_from_the_page(client, repo):
    add_context_files(repo.root)
    config = {**CONFIG, "project": project_id(repo.root)}
    plan = client.json("/api/plan", config)
    assert plan["runs"] == 4 and plan["cost"] is None and plan["tasks"][0]["subject"] == "Make session expiry configurable"

    started = client.json("/api/start", config)
    assert started["runs"] == 4
    job = wait_for_job(client)
    assert job["state"] == "done" and job["finished_runs"] == 4 and job["log"][-1] == "Finished."

    listed = client.json("/api/experiments")["experiments"]
    assert [e["id"] for e in listed] == [started["experiment"]] and listed[0]["finished"] == 2 and listed[0]["runs_left"] == 0
    query = f"project={config['project']}&id={started['experiment']}"
    shown = client.json(f"/api/experiment?{query}")
    saved = outcome.load_report(outcome.saved_evals(repo)[0])
    assert shown["summary"] == json.loads(saved.to_json())["summary"] and shown["text"] == saved.render()
    assert client.json("/api/plan", config)["cost"] == pytest.approx(4 * 0.375)  # now there are runs to go by

    for fmt in ("json", "csv", "html"):
        res, text = client.send(f"/api/export?{query}&format={fmt}")
        assert res.status == 200 and "Make session expiry configurable" in text
    client.json(f"/api/export?{query}&format=exe", status=400)
    for bad in ("..", "../../app", "nope"):
        client.json(f"/api/experiment?project={config['project']}&id={bad}", status=404)


def test_stop_and_resume_from_the_page(repo, home, monkeypatch):
    monkeypatch.setattr(outcome, "find_claude", lambda name: name)
    add_context_files(repo.root)
    agent, reached, go = fake_agent(), threading.Event(), threading.Event()

    def waiting(*args):
        reached.set()
        assert go.wait(30)
        return agent(*args)

    page = Observatory(repo, home=home, runner=waiting)
    config = {**CONFIG, "project": project_id(repo.root)}
    page.start(config)
    assert reached.wait(60)
    with pytest.raises(ApiError, match="already running"):
        page.start(config)
    page.stop()
    go.set()
    page.job.thread.join(60)
    assert len(agent.calls) == 1 and page.job.state == "done"  # the current run finished, and no more started
    card = page.experiments()[0]
    assert card["stopped"] == "You stopped it." and card["runs_left"] == 3

    page.resume({"project": config["project"], "experiment": card["id"]})
    page.job.thread.join(120)
    assert len(agent.calls) == 4 and page.experiments()[0]["runs_left"] == 0
    with pytest.raises(ApiError, match="already complete"):
        page.resume({"project": config["project"], "experiment": card["id"]})
    with pytest.raises(ApiError, match="No experiment is running"):
        page.stop()


def test_a_usage_limit_shows_as_stopped(repo, home, monkeypatch):
    monkeypatch.setattr(outcome, "find_claude", lambda name: name)
    add_context_files(repo.root)
    page = Observatory(repo, home=home, runner=limited_after(fake_agent(), 1))
    page.start({**CONFIG, "project": project_id(repo.root)})
    page.job.thread.join(60)
    assert "usage limit" in page.job.log[-1] and page.job.finished_runs == 1
    assert page.experiments()[0]["runs_left"] == 4  # the repeat it cut off is done again in both conditions


@pytest.mark.parametrize("change, message", [
    ({"model": "--dangerously-skip-permissions"}, "model name"),  # it becomes a command-line argument
    ({"n": 0}, "n must be"), ({"n": "5"}, "n must be"), ({"repeats": 1000}, "repeats must be"),
    ({"conditions": []}, "at least one"), ({"conditions": ["bogus"]}, "Unknown condition"), ({"project": "nope"}, "No such project"),
])
def test_bad_settings_are_refused(repo, home, change, message):
    add_context_files(repo.root)
    page = Observatory(repo, home=home)
    with pytest.raises((ApiError, ValueError), match=message):
        page.start({**CONFIG, "project": project_id(repo.root), **change})
    assert page.job is None


def test_exports_are_safe_to_open():
    run = outcome.RunResult("full", ok=True, cost_usd=0.5, usage={"input_tokens": 10}, error="")
    case = outcome.CaseOutcome("abcdef0123", "=cmd()<script>", "p", ["a.py"], runs={"full": run})
    report = outcome.OutcomeReport(["full"], {}, [case])
    row = next(csv.DictReader(io.StringIO(report.to_csv())))
    assert row["subject"] == "'=cmd()<script>" and row["cost_usd"] == "0.5" and row["tokens"] == "10"
    assert "<script>" not in report.to_html() and "&lt;script&gt;" in report.to_html()


def test_report_days_and_json(repo, home, monkeypatch):
    monkeypatch.chdir(repo.root)
    monkeypatch.setattr("pathlib.Path.home", lambda: home)
    folder = home / ".claude" / "projects" / "app"
    from tiffinai.report import claude_project_dir

    folder.rename(claude_project_dir(repo.root, home))
    runner = CliRunner()
    r = runner.invoke(app, ["labs", "report", "--all", "--days", "7", "--json"])
    assert r.exit_code == 0 and json.loads(r.output)["total_tokens"] == 1010
    assert "6,020" in runner.invoke(app, ["labs", "report", "--all"]).output
    assert runner.invoke(app, ["labs", "report", "--json"]).exit_code == 1


import pytest as _pytest  # noqa: E402

pytestmark = _pytest.mark.slow  # starts programs or runs whole evals: skipped by `pytest -m "not slow"`
