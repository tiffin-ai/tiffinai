"""Sessions Tiffin AI starts itself. A fake Claude Code stands in: what the real one does was checked by hand
(Claude Code 2.1.345: a resumed conversation can change model and remembers the earlier turns)."""

import json

from typer.testing import CliRunner

from tiffinai import managed
from tiffinai.cli import app
from tiffinai.complexity import assess
from tiffinai.managed import Session, Turn, claude_command, launch_command, read_events
from tiffinai.routing import Limits

runner = CliRunner()


def fake_claude(session_id="s-1", costs=(0.01, 0.30), denied=()):
    """Answers like `claude -p --output-format stream-json`: it starts with the model it was given, and reports
    the conversation's total cost so far."""
    calls = []

    def run(cmd, cwd):
        calls.append(cmd)
        model = cmd[cmd.index("--model") + 1] if "--model" in cmd else "claude-sonnet-5-5"
        n = len(calls)
        yield json.dumps({"type": "system", "subtype": "init", "model": model, "session_id": session_id, "apiKeySource": "none"})
        yield json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": f"answer {n}"}, {"type": "tool_use", "name": "Read"}]}})
        yield json.dumps({"type": "result", "result": f"answer {n}", "total_cost_usd": costs[min(n, len(costs)) - 1], "session_id": session_id,
                          "permission_denials": [{"tool_name": t} for t in denied]})

    return run, calls


def session(run, **kw):
    return Session("/repo", kw.pop("limits", Limits()), assess, run=run, **kw)


def test_reading_the_agents_events():
    turn = read_events([
        '{"type":"system","subtype":"init","model":"claude-haiku-5-5","session_id":"abc","apiKeySource":"none"}',
        "not json",
        '{"type":"assistant","message":{"content":[{"type":"tool_use","name":"Bash"}]}}',
        '{"type":"result","result":"done","total_cost_usd":0.02,"permission_denials":[{"tool_name":"Bash"}],"is_error":true,"subtype":"error_max_turns"}',
    ], Turn("x", "claude-haiku-5-5", "low"))
    assert turn.model_confirmed and turn.session_id == "abc" and turn.billing == "your Claude login (no API key)"
    assert turn.tools == ["Bash"] and turn.denied == ["Bash"] and turn.error == "error_max_turns" and turn.cost == 0.02


def test_commands_never_loosen_permissions():
    cmd = claude_command("hi", "claude-opus-5-5", "high", "abc")
    assert cmd[cmd.index("--permission-prompts") + 1] == "none"  # anything that would ask is refused
    assert "--permission-mode" not in cmd and not any("bypass" in c or "skip" in c for c in cmd)
    assert cmd[cmd.index("--resume") + 1] == "abc"
    assert launch_command("claude-haiku-5-5", "low", "Fix the typo") == ["claude", "--model", "claude-haiku-5-5", "--effort", "low", "Fix the typo"]
    assert launch_command(None, None, "") == ["claude"]


def test_each_request_gets_its_model_in_one_conversation():
    run, calls = fake_claude()
    s = session(run)
    first = s.ask("Fix README typo")
    second = s.ask("Add pagination to the users endpoint")
    assert "--resume" not in calls[0] and calls[1][calls[1].index("--resume") + 1] == "s-1"
    assert (first.observed_model, second.observed_model) == ("claude-haiku-5-5", "claude-sonnet-5-5")
    assert second.model_confirmed and second.tools == ["Read"]
    assert s.spent() == 0.30  # the second report holds the first: counted once


def test_sensitive_or_vague_requests_keep_the_model():
    run, calls = fake_claude()
    s = session(run)
    s.ask("Add pagination to the users endpoint")
    s.ask("Modify payment authorization")
    s.ask("keep going")
    assert [c[c.index("--model") + 1] for c in calls] == ["claude-sonnet-5-5"] * 3


def test_locked_and_capped():
    run, calls = fake_claude()
    session(run, automatic=False, model="claude-opus-5-5", effort="high").ask("Fix README typo")
    assert calls[-1][calls[-1].index("--model") + 1] == "claude-opus-5-5"
    session(run, limits=Limits(max_model="standard", max_effort="medium")).ask("Investigate the race condition in the job queue")
    assert calls[-1][calls[-1].index("--model") + 1] == "claude-sonnet-5-5" and calls[-1][calls[-1].index("--effort") + 1] == "medium"


def test_escalation_once_and_within_the_ceiling():
    run, calls = fake_claude()
    s = session(run, limits=Limits(max_model="advanced"))
    s.ask("Add pagination to the users endpoint")
    up = s.escalate()
    assert up is not None and up.observed_model == "claude-opus-5-5" and "did not finish" in up.prompt
    s2 = session(fake_claude()[0], limits=Limits(max_model="standard"))
    s2.ask("Add pagination to the users endpoint")
    assert s2.escalate() is None  # never above the ceiling
    s3 = session(fake_claude()[0])
    s3.ask("Add pagination to the users endpoint")
    s3.escalate()
    s3.turns.pop()  # as if asking again about the same request
    assert s3.escalate() is None  # once per request


def test_an_agent_that_wont_start_is_an_error_not_a_crash():
    def broken(cmd, cwd):
        raise OSError("not found")

    turn = session(broken).ask("Fix README typo")
    assert turn.error.startswith("could not start") and turn.observed_model is None


def test_launch_asks_first_and_passes_the_model(repo, monkeypatch):
    monkeypatch.chdir(repo.root)
    ran = []
    monkeypatch.setattr("shutil.which", lambda name: "/bin/" + name)
    monkeypatch.setattr("subprocess.call", lambda cmd, cwd=None: ran.append(cmd) or 0)
    done = runner.invoke(app, ["labs", "launch", "Fix README typo"], input="n\n")
    assert done.exit_code == 0 and ran == []  # declined: nothing started
    done = runner.invoke(app, ["labs", "launch", "Fix README typo", "--yes"])
    assert ran == [["claude", "--model", "claude-haiku-5-5", "--effort", "low", "Fix README typo"]]


def test_the_session_command(repo, monkeypatch):
    monkeypatch.chdir(repo.root)
    run, calls = fake_claude(denied=("Edit",))
    monkeypatch.setattr("shutil.which", lambda name: "/bin/" + name)
    monkeypatch.setattr(managed, "run_process", run)
    original = managed.Session.__init__

    def with_fake(self, *a, **k):
        original(self, *a, **k)
        self.run = run

    monkeypatch.setattr(managed.Session, "__init__", with_fake)
    done = runner.invoke(app, ["labs", "session", "--auto"], input="Fix README typo\n/usage\n/quit\n")
    assert "claude-haiku-5-5 (as asked)" in done.output and "refused, needs your permission: Edit" in done.output
    assert "claude --resume s-1" in done.output and "1 requests" in done.output


def test_a_switch_must_pay_for_itself():
    w = managed.weigh_switch("claude-opus-5-5", "claude-sonnet-5-5", 60_000, "standard")
    assert not w.worth and w.move > w.stay and "read the 60,000-token conversation again" in w.why
    assert managed.weigh_switch("claude-opus-5-5", "claude-sonnet-5-5", 20_000, "standard").worth
    assert managed.weigh_switch("claude-opus-5-5", "claude-haiku-5-5", 0, "trivial").worth  # nothing cached to lose
    up = managed.weigh_switch("claude-haiku-5-5", "claude-opus-5-5", 500_000, "complex")
    assert up.worth and up.stay is None  # going up is about what the task needs
    assert not managed.weigh_switch("my-own-model", "claude-haiku-5-5", 1000, "trivial").worth  # can't be weighed


def big_conversation(context=60_000):
    """A fake Claude Code whose turns report a long conversation read from cache."""
    calls = []

    def run(cmd, cwd):
        calls.append(cmd)
        model = cmd[cmd.index("--model") + 1] if "--model" in cmd else "claude-opus-5-5"
        yield json.dumps({"type": "system", "subtype": "init", "model": model, "session_id": "s", "apiKeySource": "none"})
        yield json.dumps({"type": "result", "result": "ok", "total_cost_usd": 0.5, "session_id": "s", "num_turns": 2,
                          "usage": {"input_tokens": 100, "cache_read_input_tokens": 2 * context - 100, "cache_creation_input_tokens": 0}})

    return run, calls


def test_a_long_conversation_stays_on_its_model_for_a_small_follow_up():
    run, calls = big_conversation()
    s = session(run, model="claude-opus-5-5")
    s.ask("Investigate the race condition in the job queue")
    assert s.context_tokens() == 60_000
    rec, model, _ = s.plan("Add pagination to the users endpoint")
    assert model == "claude-opus-5-5" and any("Staying on claude-opus-5-5" in n for n in rec.notes)
    rec, model, _ = s.plan("Investigate the deadlock in the scheduler")
    assert model == "claude-opus-5-5"  # same tier: nothing to weigh


def test_going_down_counts_the_way_back():
    # Alone, Opus -> Haiku pays for itself even in a long conversation; with hard requests just before, the
    # conversation will likely need Opus again, and writing it back into Opus's cache costs more than it saves.
    assert managed.weigh_switch("claude-opus-5-5", "claude-haiku-5-5", 60_000, "trivial").worth
    back = managed.weigh_switch("claude-opus-5-5", "claude-haiku-5-5", 60_000, "trivial", return_chance=1.0)
    assert not back.worth and "need claude-opus-5-5 again" in back.why
    run, _ = big_conversation()
    s = session(run, model="claude-opus-5-5")
    s.ask("Investigate the race condition in the job queue")
    assert s.return_chance() == 1.0
    _, model, _ = s.plan("Fix a typo in README.md")
    assert model == "claude-opus-5-5"
