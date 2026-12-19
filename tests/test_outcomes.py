"""After a request: the user's check, whose failure it was, one more try higher, what that teaches, and budgets."""

import time

import pytest
from typer.testing import CliRunner

from tiffinai import routing
from tiffinai.cli import app
from tiffinai.complexity import assess
from tiffinai.managed import Session, Turn, classify, looks_environmental
from tiffinai.routing import Limits, add_spend, budget_left, learned_steps, read_limits, recommend, set_limit

from .test_engine import Client
from .test_managed import fake_claude

runner = CliRunner()


def test_whose_failure_it_is():
    ok = Turn("x", None, None)
    assert classify(ok, 0, "") == "passed"
    assert classify(ok, 1, "FAILED tests/test_cart.py::test_total - assert 3 == 4") == "agent"
    assert classify(ok, 127, "pytest: command not found") == "environment"
    assert classify(ok, 1, "ModuleNotFoundError: No module named 'redis'") == "environment"
    assert classify(Turn("x", None, None, denied=["Bash"]), 1, "1 failed") == "permission"
    assert classify(Turn("x", None, None, error="error_max_turns"), None, "") == "agent"
    assert classify(Turn("x", None, None, error="API error: rate limit reached"), None, "") == "provider"
    assert classify(Turn("x", None, None, error="cancelled"), None, "") == "cancelled"
    assert classify(ok, None, "") == "unchecked"
    assert looks_environmental(1, "'npm' is not recognized as an internal or external command")


def checker(*codes):
    """A check that answers with these exit codes in turn."""
    answers = list(codes)
    return lambda command, cwd: (answers.pop(0), "1 failed: assert 3 == 4")


def session(repo, check, **kw):
    run, calls = fake_claude(costs=(0.01, 0.05, 0.09))
    return Session(str(repo.root), Limits(), assess, run=run, verify="pytest -q", check=check, project=repo, **kw), calls


def test_a_failure_that_is_the_agents_is_tried_once_more_higher(repo):
    s, calls = session(repo, checker(1, 1, 0), auto_escalate=True)
    first = s.ask("Add pagination to the users endpoint")
    assert first.outcome == "agent" and first.verified is False
    assert len(calls) == 2 and calls[1][calls[1].index("--model") + 1] == "claude-opus-5-5"  # once, one tier up
    second = s.turns[-1]
    assert second.escalated and second.outcome == "passed" and second.complexity == "standard"
    rows = routing.outcome_rows(repo)
    assert [(c, t, o, e) for c, t, o, e in rows] == [("standard", "standard", "agent", 0), ("standard", "advanced", "passed", 1)]


def test_failures_that_arent_the_agents_are_not_tried_higher(repo):
    for codes, outcome in (((127, 127), "environment"), ((1, 0), "flaky")):
        s, calls = session(repo, lambda command, cwd, c=list(codes): (c.pop(0), "command not found" if codes[0] == 127 else "1 failed"), auto_escalate=True)
        turn = s.ask("Add pagination to the users endpoint")
        assert turn.outcome == outcome and len(calls) == 1, outcome


def rows(complexity, tier, outcomes):
    return [(complexity, tier, o, int(o == "escalated")) if o != "escalated" else (complexity, tier, "passed", 1) for o in outcomes]


def test_learning_needs_evidence_and_only_raises():
    assert learned_steps(rows("standard", "standard", ["agent"] * 7)) == {}  # seven is not enough
    raised = learned_steps(rows("standard", "standard", ["agent"] * 4 + ["escalated"] + ["passed"] * 3))
    assert raised["standard"][0] == "advanced" and "5 of 8" in raised["standard"][1]
    assert learned_steps(rows("standard", "standard", ["passed"] * 20)) == {}  # doing well never lowers it
    assert learned_steps(rows("standard", "standard", ["environment"] * 10 + ["permission"] * 10)) == {}  # not the model's fault
    assert learned_steps(rows("complex", "advanced", ["agent"] * 8))["complex"][0] == "maximum"
    rec = recommend(assess("Add pagination to the users endpoint"), learned=raised)
    assert rec.tier == "advanced" and rec.model == "claude-opus-5-5" and any("Raised to advanced" in n for n in rec.notes)
    assert recommend(assess("Add pagination to the users endpoint"), limits=Limits(learning=False), learned=raised).tier == "standard"
    assert recommend(assess("Add pagination to the users endpoint"), limits=Limits(max_model="standard"), learned=raised).tier == "standard"  # the ceiling wins


def test_budgets(own_home):
    set_limit("budget_daily", "1")
    set_limit("budget_monthly", "20")
    limits = read_limits()
    assert (limits.budget_daily, limits.budget_monthly) == (1.0, 20.0)
    assert budget_left(limits) == []
    add_spend(0.6)
    add_spend(0.5, now=time.time() - 3 * 86400)  # three days ago: not today
    add_spend(0.5)
    assert len(budget_left(limits)) == 1 and "today" in budget_left(limits)[0]
    set_limit("budget_daily", "off")
    assert read_limits().budget_daily is None and budget_left(read_limits()) == []
    for bad in ("-1", "five"):
        with pytest.raises(ValueError):
            set_limit("budget_monthly", bad)
    set_limit("learning", "off")
    assert read_limits().learning is False


def test_the_engine_stops_at_the_budget_unless_told(repo, monkeypatch, own_home):
    monkeypatch.chdir(repo.root)
    assert runner.invoke(app, ["init"]).exit_code == 0
    set_limit("budget_daily", "0.5")
    add_spend(0.75)
    run, _calls = fake_claude()
    c = Client(repo, runner=run)
    c.call("initialize", {})
    key = c.call("session/start", {"auto": True})["result"]["session"]
    c.engine._call("session/send", c.n + 1, {"session": key, "prompt": "Fix README typo"})
    assert c.last()["error"]["code"] == -32006 and "$0.75" in c.last()["error"]["message"]
    c.engine._call("session/send", c.n + 2, {"session": key, "prompt": "Fix README typo", "override": True})
    assert "result" in c.last()


def test_the_report_shows_outcomes_and_spend(repo, monkeypatch, own_home):
    monkeypatch.chdir(repo.root)
    routing.record_outcome(repo, "standard", "standard", "agent", False, 0.2)
    add_spend(0.2)
    text = runner.invoke(app, ["labs", "routing", "report"]).output
    assert "standard on standard: agent 1" in text and "$0.20" in text and "not what you pay" in text
