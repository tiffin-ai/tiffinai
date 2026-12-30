"""What a benchmark shows: how a run ended, what a solved task cost, whether fewer were solved, and what may be published."""

import csv
import io
import json
import re
from pathlib import Path

import pytest

from tiffinai import study
from tiffinai.outcome import CaseOutcome, OutcomeReport, RunResult, Task, run_order, tests_that_passed as count_passed
from tiffinai.study import Cleaner, Leak, Planned, against, arm, baseline_first, chart, outcome_of, render_study, share_range


def run(condition="full", solved=True, cost=1.0, **kw) -> RunResult:
    given = {"ok": True, "tests_passed": solved, "cost_usd": cost, "usage": {"input_tokens": int(1000 * (cost or 0))}, "seconds": 10 * (cost or 0), "requests": 5, "model": "claude-x", "agent_version": "2"}
    return RunResult(condition, **{**given, **kw})


def report(*tasks: dict[str, list[RunResult]], repeats=1, **kw) -> OutcomeReport:
    """Each task: condition -> its runs, one per repeat."""
    names = list(tasks[0])
    cases = [
        CaseOutcome(f"{i:040x}", f"Task {i}", "do it", ["a.py"], {n: t[n][trial] for n in names if trial < len(t[n])}, trial + 1)
        for i, t in enumerate(tasks) for trial in range(max(len(r) for r in t.values()))
    ]
    todo = [Task(f"{i:040x}", f"Task {i}", "do it", ["a.py"], passing=[2, 6]) for i in range(len(tasks))]
    return OutcomeReport(names, {"repeats": repeats, "model": "claude-x"}, cases, tasks=todo, **kw)


def test_how_a_run_ended():
    assert outcome_of(run(), [2, 6]) == "solved"
    assert outcome_of(run(solved=False, tests_ok=4), [2, 6]) == "partial"  # more than before, not all
    assert outcome_of(run(solved=False, tests_ok=2), [2, 6]) == "failed"
    assert outcome_of(run(solved=False, tests_ok=0), [2, 6]) == "failed"  # it broke the import: nothing ran
    assert outcome_of(run(solved=False, tests_ok=4), []) == "failed"  # nobody counted them before
    assert outcome_of(run(solved=False, ok=False, error_type="timeout"), [2, 6]) == "failed"  # its own doing: it counts
    assert outcome_of(run(solved=None, ok=False, error_type="judge"), [2, 6]) == "infrastructure"


@pytest.mark.parametrize("output, passed", [
    ("....\n133 passed in 4.85s\n", 133),
    ("FAILED tests/a.py::b - 3 passed in the text\n1 failed, 25 passed, 2 warnings in 1.46s\n", 25),
    ("10 errors in 0.54s\n", 0),
    ("===== 1 failed, 4 passed in 61.20s (0:01:01) =====\n", 4),
    ("  res\n    ✔ works\n\n  75 passing (2s)\n  1 failing\n\n  1) res: 9 passing marks\n", 75),
    ("Ran 40 tests in 3.2s\n\nFAILED (failures=2, errors=1, skipped=3)\n", 34),
    ("Ran 5 tests in 0.1s\n\nOK (expected failures=1)\n", 5),
    ("FAIL: test_a (x.T.test_a) (n=1)\nFAIL: test_a (x.T.test_a) (n=2)\nFAIL: test_a (x.T.test_a) [n=3]\nRan 3 tests in 0.1s\n\nFAILED (failures=3)\n", 2),
    ("Segmentation fault\n", None),
])
def test_counting_passed_tests(output, passed):
    assert count_passed(output) == passed


def test_a_solved_task_costs_what_the_failures_cost_too():
    timed_out = run(solved=False, cost=6.0, ok=False, error_type="timeout", cost_estimated=True)
    r = report({"full": [run()], "tiffin": [run("tiffin", cost=0.5)]}, {"full": [run()], "tiffin": [timed_out]})
    full, tiffin = arm({"a": r}, "full"), arm({"a": r}, "tiffin")
    assert full["per_solved_usd"] == 1.0
    assert tiffin["spent_usd"] == 6.5 and tiffin["per_solved_usd"] == 6.5  # not 0.50: the run that failed cost money
    assert tiffin["failed"] == 1 and tiffin["stopped"] == {"timeout": 1} and tiffin["estimated_cost"] == 1
    never = report({"full": [run(solved=False)]})
    assert arm({"a": never}, "full")["per_solved_usd"] == float("inf") and re.search(r"cost per solved task +never", render_study({"a": never}))


def test_solving_less_never_looks_cheaper():
    """Left out of the median, the dear tasks it failed at would make this condition five times cheaper."""
    cheap_ones = [{"full": [run(cost=0.1)], "tiffin": [run("tiffin", cost=0.1)]} for _ in range(5)]
    dear_ones = [{"full": [run()], "tiffin": [run("tiffin", solved=False)]} for _ in range(5)]
    r = {"a": report(*cheap_ones, *dear_ones)}
    full, tiffin = arm(r, "full"), arm(r, "tiffin")
    assert full["median_per_solved_usd"] == pytest.approx(0.55) and tiffin["median_per_solved_usd"] == float("inf")
    assert (full["per_solved_usd"], tiffin["per_solved_usd"]) == pytest.approx((0.55, 1.10))
    assert "half of the tasks were never solved" in chart(r)
    few = {"a": report(*({"full": [run(cost=0.2, solved=i < 3)]} for i in range(10)))}
    assert arm(few, "full")["per_solved_range"][1] == float("inf") and "or more)" in render_study(few)  # some draws solve nothing


def test_an_unknown_cost_is_not_nothing():
    r = {"a": report({"full": [run()], "tiffin": [run("tiffin", cost=None, seconds=9, usage={})]})}
    assert arm(r, "tiffin")["per_solved_usd"] is None and against(r, "full", "tiffin")["per_solved"] is None
    assert "unknown" in render_study(r) and "a cost is unknown" in chart(r)


def test_a_run_nobody_can_help_is_left_out_and_said():
    broken = run("tiffin", ok=False, solved=None, error_type="judge", error="Docker stopped", cost=3.0)
    r = report({"full": [run()], "tiffin": [broken]}, {"full": [run()], "tiffin": [run("tiffin")]})
    r.discarded = [{"hash": "0" * 40, "trial": 1, "run": run("tiffin", cost=2.0, ok=False, error_type="usage_limit")}]
    a = arm({"a": r}, "tiffin")
    assert (a["tasks"], a["runs"], a["left_out"], a["done_again"]) == (1, 1, 1, 1)
    assert a["spent_usd"] == 1.0 and a["spent_everything_usd"] == 6.0
    assert "$6.000 with the 2 runs left out" in render_study({"a": r})
    assert arm({"a": r}, "full")["tasks"] == 1  # the same tasks in both, or they aren't compared


def test_the_guardrail_needs_enough_tasks():
    def compared(n, worse=0):
        return against({"a": report(*({"full": [run()], "tiffin": [run("tiffin", solved=i >= worse)]} for i in range(n)))}, "full", "tiffin")

    few = compared(5)
    assert few["guardrail"] == "not shown" and few["solved_range"] == (-0.6, 0.6)  # five solved of five is not certainty
    assert compared(40)["guardrail"] == "held"
    assert compared(40, worse=20)["guardrail"] == "broken"
    assert compared(40, worse=2)["guardrail"] == "not shown"  # two tasks fewer: it could be nothing, or five
    low, high = share_range(1.0, 5)
    assert 0.5 < low < 0.6 and high == 1.0


def test_tasks_are_drawn_again_within_each_repo():
    cheap = report(*({"full": [run()], "tiffin": [run("tiffin", cost=0.5)]} for _ in range(5)))
    dear = report(*({"full": [run(cost=10)], "tiffin": [run("tiffin", cost=5)]} for _ in range(5)))
    row = against({"a": cheap, "b": dear}, "full", "tiffin")
    assert row["per_solved"] == pytest.approx(-0.5) and row["per_solved_range"] == pytest.approx((-0.5, -0.5))
    # Mixed draws would move the total between 5 and 100; five of each repo always make 55.
    assert arm({"a": cheap, "b": dear}, "full")["per_solved_range"] == pytest.approx((5.5, 5.5))

    # One task of each repo: drawn within the repo it would always be the same, and any loss a certain one.
    six = {str(i): report({"full": [run()], "tiffin": [run("tiffin", solved=i > 0)]}) for i in range(6)}
    row = against(six, "full", "tiffin")
    assert row["guardrail"] == "not shown" and row["solved_range"][0] < row["solved"] < 0 <= row["solved_range"][1]


def test_a_result_lies_within_its_own_range():
    r = {"a": report(*({"full": [run(seconds=40), run(seconds=42 + i), run(seconds=200)]} for i in range(10)), repeats=3)}
    low, high = arm(r, "full")["median_range"]["seconds"]
    assert low <= arm(r, "full")["spread"]["seconds"][1] <= high < 100


def test_each_tasks_difference_is_shown():
    r = {"shop": report({"full": [run()], "tiffin": [run("tiffin", cost=1.5, solved=False)]})}
    text = render_study(r)
    assert "1/1 > 0/1" in text and "$1.000 > $1.500" in text and "+5s" in text
    row = next(csv.DictReader(io.StringIO(study._deltas(r))))
    assert (row["task_id"], row["arm"], row["cost_usd_difference"], row["solved_arm"]) == ("shop-000000000", "tiffin", "0.5", "0")


def test_the_order_is_random_fair_and_the_same_again():
    orders = run_order(("a", "b"), 10, seed=1)
    assert orders == run_order(("a", "b"), 10, seed=1) != run_order(("a", "b"), 10, seed=2)
    assert sum(o[0] == "a" for o in orders) == 5
    three = run_order(("a", "b", "c"), 30, seed=0)
    assert [sum(o[0] == c for o in three) for c in "abc"] == [10, 10, 10]
    assert len({tuple(o) for o in three}) == 6  # not always the same neighbour


def test_an_estimate_comes_from_runs_with_the_same_model(monkeypatch):
    past = {("here", "claude-x"): [0.1, 0.3], ("there", "claude-x"): [1.0] * 4, ("there", "claude-y"): [9.0]}
    monkeypatch.setattr(study, "past_costs", lambda project, model, evals: past.get((project, model), []))

    def estimate(*plans, spend=None):
        return study.estimate([Planned(*p) for p in plans], ["there"], spend)

    own = estimate(("here", 10, "claude-x"))
    assert own.typical == pytest.approx(2.0) and own.high > own.typical and "no spending limit" in own.render() and "2 earlier runs" in own.basis
    other = estimate(("new", 10, "claude-x", 2.0))
    assert other.typical == pytest.approx(10.0) and other.ceiling == 20.0 and "on others" in other.render()
    assert estimate(("new", 10, "claude-x"), spend=4.0).high == 4.0  # it can't pass the limit
    unknown = estimate(("here", 10, "claude-z", 0.5))
    assert unknown.typical is None and "nothing says what it would cost" in unknown.render() and "$5.00" in unknown.render() and unknown.dearest == 0.5

    # Two resumed benchmarks, each with its own model and limit: the limit of one says nothing about the other.
    both = estimate(("here", 10, "claude-x", 0.2), ("there", 5, "claude-y"))
    assert both.typical == pytest.approx(10 * 0.2 + 45) and both.ceiling is None and both.dearest == 9.0
    assert estimate(("here", 10, "claude-x", 0.2), ("there", 5, "claude-y", 10.0)).ceiling == 52.0


@pytest.fixture
def janes(monkeypatch):
    monkeypatch.setattr(study.Path, "home", lambda: Path("C:/Users/Jane Roe"))
    monkeypatch.setattr(study.getpass, "getuser", lambda: "Jane Roe")
    monkeypatch.setattr(study.tempfile, "gettempdir", lambda: "C:\\Users\\Jane Roe\\AppData\\Local\\Temp")
    return Cleaner(["jane.roe77@example.com"])


def test_nothing_of_this_computer_is_published(tmp_path, janes):
    lines = [
        {"type": "system", "subtype": "init", "cwd": "C:\\Users\\Jane Roe\\AppData\\Local\\Temp\\eval\\a", "session_id": "s", "memory_paths": {"auto": "x"}},
        {"type": "rate_limit_event", "rate_limit_info": {"utilization": 0.49}},
        {"type": "result", "subtype": "success", "credential_expires_at": "2027-01-01", "summarizes_uuid": "u", "usage": {"input_tokens": 3, "service_tier": "x"}},
        {"type": "something new", "account": "x"},
    ]
    out = [json.loads(line) for line in janes.transcript("\n".join(json.dumps(line) for line in lines) + '\n{"half a li').splitlines()]
    # A list of what may go out: what a new version of Claude Code adds stays in until somebody has looked at it.
    assert out == [{"type": "system", "subtype": "init", "cwd": "<temp>\\eval\\a"}, {"type": "result", "subtype": "success", "usage": {"input_tokens": 3}}]


@pytest.mark.parametrize("written, cleaned", [
    ("cd /c/Users/Jane Roe/x", "cd <home>/x"),
    ("c:/users/jane roe/y", "<home>/y"),
    ("C:/Users/Jane\\ Roe/AppData/Local/Temp/z", "<temp>/z"),
    ("file:///C:/Users/Jane%20Roe/x", "file:///<home>/x"),
    ('{"p": "C:\\\\Users\\\\Jane Roe\\\\x"}', '{"p": "<home>\\\\x"}'),
    ("projects/C--Users-Jane-Roe-AppData-Local-Temp-eval", "projects/<temp>-eval"),
    ("rg 'Jane\\sRoe'", "rg '<user>'"),
    ("by JANE_ROE <Jane.Roe77@Example.com>", "by <user> <<user>>"),
    ("Temp/pytest-of-Jane Roe/x and myJane Roe2", "Temp/pytest-of-<user>/x and my<user>2"),
])
def test_every_way_to_write_the_name(tmp_path, janes, written, cleaned):
    assert janes.text(written) == cleaned
    (tmp_path / "a.txt").write_text(written, encoding="utf-8")
    with pytest.raises(Leak, match="a.txt:1"):
        janes.check(tmp_path)
    (tmp_path / "a.txt").write_text(cleaned, encoding="utf-8")
    janes.check(tmp_path)


def test_a_leak_stops_the_export(tmp_path, janes):
    for leak in ("signed Jane Roe", "C:\\Users\\JANERO~1\\AppData"):  # Windows' short form of the folder too
        (tmp_path / "bad.txt").write_text("fine\n" + leak, encoding="utf-8")
        with pytest.raises(Leak, match="bad.txt:2"):
            janes.check(tmp_path)


def test_a_name_that_is_a_word_does_not_damage_the_code(tmp_path, monkeypatch):
    monkeypatch.setattr(study.Path, "home", lambda: Path("/root"))
    monkeypatch.setattr(study.getpass, "getuser", lambda: "max")
    monkeypatch.setattr(study.tempfile, "gettempdir", lambda: "/tmp")
    clean = Cleaner()
    clean._swaps = [(find, mark) for find, mark in clean._swaps if "C:" not in find.pattern]  # what resolve() adds on Windows
    code = "return max(values) in src/root.py and src/tmp/a.py, --max-turns"
    assert clean.text(code) == code and clean.value({"max_turns": 40}) == {"max_turns": 40}
    assert clean.ordinary == ["max", "root"]
    monkeypatch.setattr(study.getpass, "getuser", lambda: "cooper")
    assert Cleaner().text("cooperation by Cooper, cooper2") == "cooperation by <user>, <user>2"
    monkeypatch.setattr(study.getpass, "getuser", lambda: "runner")
    assert Cleaner().text("from runner import x") == "from runner import x" and "runner" in Cleaner().ordinary


def test_the_table_has_the_columns_of_the_plan():
    r = report({"full": [run(solved=False, tests_ok=4, error_type="timeout", ok=False)], "tiffin": [run("tiffin", added_usd=0.01)]})
    r.discarded = [{"hash": "0" * 40, "trial": 1, "run": run("full", ok=False, error_type="setup")}]
    rows = study.rows({"shop": r}, {"0" * 40: "base"}, {id(r.cases[0].runs["full"]): "logs/x.jsonl"})
    assert tuple(rows[0]) == study.COLUMNS and study.COLUMNS[:4] == ("task_id", "repo", "base_commit", "arm")
    assert rows[0]["outcome"] == "partial" and rows[0]["success"] is False and rows[0]["tests_passed"] == 4
    assert rows[0]["error_type"] == "timeout" and rows[0]["trace_path"] == "logs/x.jsonl" and rows[0]["counted"]
    alone = report({"full": [run()], "tiffin": [run("tiffin", ok=False, error_type="agent_error")]})
    assert [r["counted"] for r in study.rows({"shop": alone}, {}, {})] == [False, False]  # nothing to compare it with
    assert rows[1]["total_cost_usd"] == rows[1]["api_cost_usd"] == 1.0  # the overhead is part of it, not on top
    assert not rows[2]["counted"] and len(rows) == 3


def test_the_chart_shows_every_condition_and_escapes_names():
    r = report(*({"full": [run(cost=1 + i / 10)], "tiffin": [run("tiffin", solved=i > 0)]} for i in range(6)))
    page = chart({"<b>shop": r})
    assert page.count("<figure>") == 4 and page.count('class="dot base"') == 4 and page.count('class="dot arm"') == 4
    assert "&lt;b&gt;shop" in page and "<b>shop" not in page and "guardrail not shown" in page
    assert "http" not in page  # it needs nothing from anywhere
    baseline_first({"a": r}, "tiffin")
    assert r.conditions == ["tiffin", "full"]
    with pytest.raises(ValueError, match="not run with the condition none"):
        baseline_first({"a": r}, "none")


def test_csv_cells_cannot_be_formulas():
    from tiffinai.outcome import spreadsheet_safe

    out = io.StringIO()
    csv.writer(out).writerow([spreadsheet_safe(v) for v in ("=cmd()", -1.5, "fine")])
    assert out.getvalue().strip() == "'=cmd(),-1.5,fine"
