"""`tiffinai mine`: review comments that keep coming back, as draft rules with their evidence."""

import json
import re

from typer.testing import CliRunner

from tiffinai.checks import rule_problems
from tiffinai.chunk import parse_chunk
from tiffinai.cli import app
from tiffinai.mine import commented_line, common_paths, github_repo, group, load, parse, terms
from tiffinai.replay import replay

from .conftest import commit, git, write


def comment(pr, body, line, path="app/billing/invoices.py", who="lead", role="MEMBER", day="2026-03-01", **extra):
    return {
        "pull_request_url": f"https://api.github.com/repos/o/r/pulls/{pr}",
        "path": path,
        "diff_hunk": f"@@ -1,2 +1,3 @@\n x = 1\n+{line}",
        "body": body,
        "created_at": f"{day}T10:00:00Z",
        "user": {"login": who, "type": "User"},
        "author_association": role,
        **extra,
    }


CLOCK = [
    comment(12, "Use `clock.now()`, not `datetime.now()`: tests can't freeze it.", "    due = datetime.now()"),
    comment(15, "Please use clock.now() here.\n```suggestion\n    sent = clock.now()\n```", "    sent = datetime.now()",
            path="app/billing/reminders.py", day="2026-04-02"),
    comment(19, "datetime.now() has no timezone; `clock.now()` does.", "        at = datetime.now()",
            path="app/billing/audit.py", day="2026-05-09"),
]


def test_terms_are_names_and_calls_not_snippets_or_keywords():
    assert terms("Use `clock.now()`, not `datetime.now()`.") == ["clock.now", "datetime.now"]
    assert terms("Why call print(x) and `os.getenv('A')` here?") == ["os.getenv", "print"]
    assert terms("`if x is None:` reads better, and `None` and `self` are not findings") == []
    assert terms("Try this:\n```suggestion\nwhen = clock.now()\n```") == []


def test_the_commented_line_is_the_last_of_the_hunk():
    assert commented_line("@@ -1 +1,2 @@\n a = 1\n+b = datetime.now()") == "b = datetime.now()"
    assert commented_line("") == ""


def test_replies_bots_and_passers_by_are_left_out():
    raw = [
        *CLOCK,
        comment(20, "Agreed, `datetime.now()` again.", "x = datetime.now()", in_reply_to_id=1),
        comment(21, "`datetime.now()` is naive.", "x = datetime.now()", who="Copilot", role="CONTRIBUTOR"),
        comment(22, "`datetime.now()`?", "x = datetime.now()", who="passer", role="NONE"),
    ]
    raw[4]["user"]["type"] = "Bot"
    kept, read = parse(raw)
    assert read == 6 and [c.pr for c in kept] == [12, 15, 19]
    assert [c.pr for c in parse(raw, everyone=True)[0]] == [12, 15, 19, 22]


def test_someone_who_reviews_often_counts_even_if_github_calls_them_a_contributor():
    raw = [comment(pr, "`datetime.now()` again", "x = datetime.now()", who="quiet", role="CONTRIBUTOR") for pr in (1, 2)]
    assert parse(raw)[0] == []  # two pull requests: not yet a regular reviewer
    raw.append(comment(3, "and here", "y = 1", who="quiet", role="CONTRIBUTOR"))
    assert [c.pr for c in parse(raw)[0]] == [1, 2, 3]


def test_comments_about_the_same_code_in_two_pull_requests_make_a_finding():
    once = comment(30, "`legacy_label()` is going away", "label = legacy_label(x)")
    findings, about = group(parse([*CLOCK, once])[0])
    assert about == 4 and len(findings) == 1  # legacy_label came up in one pull request only
    f = findings[0]
    assert (f.term, f.call, f.prs, f.instead) == ("datetime.now", True, [19, 15, 12], ["clock.now()"])
    assert f.paths == ["app/billing/**/*.py"]
    assert f.message == "Please use clock.now() here."
    pattern = re.compile(f.pattern)
    assert pattern.search("t = datetime.now()") and not pattern.search("t = clock.datetime.now()")
    assert not pattern.search("t = datetime.nowish()")


def test_paths_cover_where_the_comments_were():
    assert common_paths(["app/a/x.py", "app/b/y.py"]) == ["app/**/*.py"]
    assert common_paths(["app/x.py", "lib/y.py"]) == ["**/*.py"]
    assert common_paths(["app/x.py", "app/y.ts"]) == ["app/**/*"]
    assert common_paths(["x.py", "y.ts"]) == []


def test_pages_saved_one_after_another_are_one_list(tmp_path):
    saved = tmp_path / "comments.json"
    saved.write_text(json.dumps(CLOCK[:2]) + "\n" + json.dumps(CLOCK[2:]), encoding="utf-8")
    assert len(load(saved)) == 3


def test_the_github_repository_comes_from_upstream_then_origin(repo):
    git(repo.root, "remote", "add", "origin", "git@github.com:me/fork.git")
    assert github_repo(repo) == "me/fork"
    git(repo.root, "remote", "add", "upstream", "https://github.com/acme/app.git")
    assert github_repo(repo) == "acme/app"


def test_mine_writes_drafts_with_their_evidence_and_replays_them(repo, monkeypatch, tmp_path):
    commit(repo.root, "Add due dates", {"app/billing/invoices.py": "due = datetime.now()\n"}, 1_700_900_000)
    saved = tmp_path / "comments.json"
    saved.write_text(json.dumps(CLOCK), encoding="utf-8")
    monkeypatch.chdir(repo.root)

    got = CliRunner().invoke(app, ["mine", "--from", str(saved), "--write"])
    assert got.exit_code == 0, got.output
    assert "1. datetime.now(): 3 comments in 3 pull requests, 2026-03-01 to 2026-05-09 (#19, #15, #12)" in got.output
    assert "Named instead: clock.now()" in got.output
    assert "Replay: would have flagged 1 of the last" in got.output

    draft = repo.root / ".context/rules/_no-datetime-now.md"
    rule = parse_chunk(draft, repo.root)
    assert rule.trial and rule_problems(rule) == []
    assert rule.paths == ["app/billing/**/*.py"] and "#19, #15, #12" in rule.body
    assert len(replay(repo, rule).flagged) == 1

    again = CliRunner().invoke(app, ["mine", "--from", str(saved), "--write", "--no-replay"])
    assert "left .context/rules/_no-datetime-now.md alone" in again.output
    as_json = json.loads(CliRunner().invoke(app, ["mine", "--from", str(saved), "--json", "--no-replay"]).stdout)
    assert as_json["findings"][0]["pull_requests"] == [19, 15, 12] and as_json["findings"][0]["replay"] is None


def test_comments_from_another_repository_are_not_replayed_here(repo, monkeypatch):
    git(repo.root, "remote", "add", "origin", "https://github.com/me/app.git")
    monkeypatch.setattr("tiffinai.cli.fetch", lambda where, limit: CLOCK)
    monkeypatch.chdir(repo.root)
    got = CliRunner().invoke(app, ["mine", "--repo", "someone/else"])
    assert got.exit_code == 0 and "Replay:" not in got.output and "from someone/else" in got.output
    assert "Replay:" in CliRunner().invoke(app, ["mine", "--repo", "Me/App"]).output


def test_a_suggested_change_alone_says_what_it_changed():
    raw = [
        comment(pr, "Same as before:\n```suggestion\n    at = clock.now()\n```", "    at = datetime.utcnow()")
        for pr in (40, 41)
    ]
    [f] = group(parse(raw)[0])[0]
    assert (f.shown, f.instead, f.message) == ("datetime.utcnow()", ["clock.now()"], "Use clock.now() instead of datetime.utcnow().")
    assert f.counts == "2 comments in 2 pull requests"
