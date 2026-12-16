"""A rule's owner and review_by: who answers for it, and when someone should look at it again."""

import json
from datetime import date

import pytest
from typer.testing import CliRunner

from tiffinai.chunk import parse_text
from tiffinai.cli import app
from tiffinai.compile import build_rules, inspect_rules
from tiffinai.contribution import make_plan, run_plan, to_json, to_markdown, to_text
from tiffinai.doctor import count_rules

from .conftest import commit, write

runner = CliRunner()


def rule_text(name: str, extra: str = "", enforce: str = "") -> str:
    return f"---\nid: {name}\npaths: ['app/**']\n{extra}{enforce}---\nText of {name}.\n"


def inspect(extra: str):
    return inspect_rules({".context/rules/r.md": rule_text("r", extra).encode()})


def errors_for(extra: str) -> list[str]:
    return inspect(extra).errors


def run(repo, monkeypatch, *args):
    monkeypatch.chdir(repo.root)
    return runner.invoke(app, list(args))


@pytest.fixture(autouse=True)
def not_in_ci(monkeypatch):
    for name in ("CI", "GITHUB_ACTIONS", "GITHUB_EVENT_NAME", "GITHUB_STEP_SUMMARY"):
        monkeypatch.delenv(name, raising=False)


# --- reading and validating ---


def test_owner_and_review_by_are_read_as_written():
    chunk = parse_text(rule_text("r", 'owner: "@ana"\nreview_by: 2027-06-30\n'), ".context/rules/r.md")
    assert (chunk.owner, chunk.review_by) == ("@ana", "2027-06-30")  # the date stays text, not a date object
    team = parse_text(rule_text("r", "owner:  payments team \n"), ".context/rules/r.md")
    assert (team.owner, team.review_by) == ("payments team", None)
    bare = parse_text(rule_text("r"), ".context/rules/r.md")
    assert (bare.owner, bare.review_by) == (None, None)


def test_good_values_pass_the_build():
    for extra in ('owner: "@ana"\nreview_by: 2027-06-30\n', "owner: platform\nreview_by: '2028-02-29'\n", ""):  # both optional
        result = inspect(extra)
        assert (result.errors, result.warnings, result.ignored) == ([], [], [])


@pytest.mark.parametrize("extra, shown", [
    ("owner:\n", '""'), ("owner: ''\n", '""'), ("owner: [ana, bo]\n", '["ana", "bo"]'), ("owner: 42\n", "42"), ("owner: true\n", "true"),
])
def test_a_bad_owner_is_a_warning_and_ignored(extra, shown):
    result = inspect(extra)
    problem = f'owner {shown} is not a name, such as "@ana" or a team, so it is ignored'
    assert result.errors == []
    assert result.warnings == [f"warning: .context/rules/r.md: {problem}"]
    assert [(c.id, c.owner) for c in result.chunks] == [("r", None)]  # the rule is still there, without an owner
    assert result.ignored == [{"id": "r", "source": ".context/rules/r.md", "field": "owner", "problem": problem}]


@pytest.mark.parametrize("value, shown", [
    ("2026-02-30", '"2026-02-30"'), ("2026-13-01", '"2026-13-01"'), ("next year", '"next year"'), ("20270630", "20270630"),
    ("2027-6-30", '"2027-6-30"'), ("", '""'), ("2027-06-30T10:00:00", '"2027-06-30T10:00:00"'),
])
def test_a_review_by_that_is_not_a_real_date_is_a_warning_and_ignored(value, shown):
    result = inspect(f"review_by: {value}\n")
    assert result.errors == []
    assert result.warnings == [
        f"warning: .context/rules/r.md: review_by {shown} is not a real date, written YYYY-MM-DD such as 2027-06-30, so it is ignored"
    ]
    assert [(c.id, c.review_by) for c in result.chunks] == [("r", None)]


def test_an_unquoted_at_sign_says_to_quote_it_and_the_rule_still_loads():
    result = inspect("owner: @ana\nreview_by: 2027-06-30\n")
    assert result.errors == []
    assert result.warnings == [
        'warning: .context/rules/r.md: owner: @ana could not be read: a value that starts with @ needs quotes, '
        'such as owner: "@ana"; it is ignored'
    ]
    assert [(c.id, c.owner, c.review_by, c.paths) for c in result.chunks] == [("r", None, "2027-06-30", ["app/**"])]
    assert [i["field"] for i in result.ignored] == ["owner"]
    # Elsewhere an unquoted @ still breaks the file, and the error says why.
    assert errors_for("description: @ana\n") == [
        'error: .context/rules/r.md: invalid rule frontmatter (a value that starts with @ needs quotes, such as owner: "@ana")'
    ]
    assert errors_for("broken: [\n") == ["error: .context/rules/r.md: invalid rule frontmatter"]


def test_a_bad_value_keeps_the_rule_and_its_check(repo, monkeypatch):
    write(repo.root, ".context/rules/r.md", rule_text("r", "owner: [a]\nreview_by: soon\n", "enforce: {kind: grep, pattern: 'TODO'}\n"))
    result = build_rules(repo)
    assert result.errors == [] and [c.id for c in result.chunks] == ["r"]
    out = run(repo, monkeypatch, "build").output
    assert 'review_by "soon" is not a real date' in out and "Build failed" not in out
    assert run(repo, monkeypatch, "build").exit_code == 0

    write(repo.root, "app/new.py", "x = 1  # TODO\n")
    checked = run(repo, monkeypatch, "check", "--base", "HEAD")
    assert checked.exit_code == 1 and "app/new.py:1: [r]" in checked.output
    assert "owner:" not in checked.output  # an owner that can't be used is not shown

    doctor = run(repo, monkeypatch, "doctor")
    assert doctor.exit_code == 1
    assert "!!  Owner or review date ignored" in doctor.output
    assert 'r: owner ["a"] is not a name' in doctor.output and 'r: review_by "soon" is not a real date' in doctor.output
    assert "Review overdue" not in doctor.output
    data = json.loads(run(repo, monkeypatch, "doctor", "--format", "json").output)
    item = next(i for s in data["sections"] for i in s["items"] if i["label"] == "Owner or review date ignored")
    assert item["status"] == "warn"
    assert [(r["id"], r["field"]) for r in item["rules"]] == [("r", "owner"), ("r", "review_by")]


# --- doctor ---


def test_doctor_lists_rules_past_their_review_date(repo, monkeypatch):
    write(repo.root, ".context/rules/old.md", rule_text("old", 'owner: "@ana"\nreview_by: 2020-01-31\n'))
    write(repo.root, ".context/rules/older.md", rule_text("older", "review_by: 2019-05-01\n"))
    write(repo.root, ".context/rules/future.md", rule_text("future", 'owner: "@bo"\nreview_by: 2999-01-01\n'))
    write(repo.root, ".context/rules/none.md", rule_text("none"))

    rules = count_rules(repo)
    assert [(o.id, o.owner, o.review_by) for o in rules.overdue] == [("older", None, "2019-05-01"), ("old", "@ana", "2020-01-31")]

    result = run(repo, monkeypatch, "doctor")
    assert result.exit_code == 1  # something wants a fix
    assert "!!  Review overdue" in result.output
    assert "2 rules past their review_by date: older (no owner, due 2019-05-01); old (@ana, due 2020-01-31)" in result.output
    assert "Ask the owner to look again" in result.output
    assert "future" not in result.output

    data = json.loads(run(repo, monkeypatch, "doctor", "--format", "json").output)
    items = [i for s in data["sections"] for i in s["items"]]
    overdue = next(i for i in items if i["label"] == "Review overdue")
    assert overdue["status"] == "warn"
    assert overdue["rules"] == [
        {"id": "older", "owner": None, "review_by": "2019-05-01", "source": ".context/rules/older.md"},
        {"id": "old", "owner": "@ana", "review_by": "2020-01-31", "source": ".context/rules/old.md"},
    ]
    assert all("rules" not in i for i in items if i is not overdue)


def test_a_review_is_overdue_only_once_its_day_has_passed(repo):
    write(repo.root, ".context/rules/r.md", rule_text("r", "review_by: 2027-06-30\n"))
    assert count_rules(repo, today=date(2027, 6, 30)).overdue == []
    assert [o.id for o in count_rules(repo, today=date(2027, 7, 1)).overdue] == ["r"]


def test_doctor_says_nothing_about_reviews_when_none_is_due(repo, monkeypatch):
    write(repo.root, ".context/rules/r.md", rule_text("r", 'owner: "@ana"\nreview_by: 2999-01-01\n'))
    assert count_rules(repo).overdue == []
    result = run(repo, monkeypatch, "doctor")
    assert "Review overdue" not in result.output
    assert result.exit_code == 0, result.output  # so the overdue review above is what doctor wanted fixed


# --- check ---

NO_PRINT = "enforce: {kind: grep, pattern: 'print\\(', message: Use the logger}\n"


@pytest.fixture
def owned(repo):
    commit(repo.root, "Add the rules", {
        ".context/rules/no-print.md": rule_text("no-print", 'owner: "@ana"\nreview_by: 2020-01-01\n', NO_PRINT),
        ".context/rules/no-todo.md": rule_text("no-todo", "", "enforce: {kind: grep, pattern: 'TODO', message: Open an issue}\n"),
    }, 1_700_500_000)
    write(repo.root, "app/new.py", "print('hi')  # TODO\n")
    return repo


def test_check_names_the_owner_next_to_a_finding(owned):
    report = run_plan(make_plan(owned), lambda c: False)
    text = to_text(report)
    assert "app/new.py:1: [no-print] Use the logger (owner: @ana)" in text
    assert "app/new.py:1: [no-todo] Open an issue\n" in text  # no owner, nothing added

    found = {v["rule_id"]: v for v in json.loads(to_json(report))["violations"]}
    assert found["no-print"]["owner"] == "@ana"
    assert found["no-todo"]["owner"] is None

    assert "| no-print (owner: \\@ana) |" in to_markdown(report)


def test_an_overdue_review_changes_nothing_about_check(owned, monkeypatch):
    """A review date that has passed is a reminder for doctor, not a failure."""
    result = run(owned, monkeypatch, "check")
    assert result.exit_code == 1  # for the findings themselves
    write(owned.root, "app/new.py", "x = 1\n")
    result = run(owned, monkeypatch, "check")
    assert result.exit_code == 0, result.output
    assert "review" not in result.output.lower()
