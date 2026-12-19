"""`tiffinai rule add` and `rule list`: rules written from answers, checked like any rule, never over another file."""

import json

import pytest
import yaml
from typer.testing import CliRunner

from tiffinai import cli, templates
from tiffinai.authoring import Draft, DraftError, check_pattern, clean_paths, literal_pattern
from tiffinai.chunk import split_frontmatter
from tiffinai.cli import app
from tiffinai.contribution import make_plan, run_plan
from tiffinai.project import Project

from .conftest import commit, git, write

CLOCK = ["--literal", "datetime.now()", "--instead", "clock.now()", "--paths", "app/**/*.py", "--why", "Tests freeze the clock."]


def run(project: Project, monkeypatch, *args, input=None, interactive=False):
    monkeypatch.chdir(project.root)
    monkeypatch.setattr(cli, "_interactive", lambda: interactive)
    return CliRunner().invoke(app, list(args), input=input)


def found(project: Project) -> list[tuple]:
    report = run_plan(make_plan(project, base="HEAD"), lambda _c: False)
    return [(v.rule_id, v.file, v.line, v.trial) for v in report.result.violations]


# --- patterns from what people type ---


def test_a_literal_is_found_as_written_and_as_a_whole_name():
    import re

    p = re.compile(literal_pattern("datetime.now()"))
    assert p.pattern == r"(?<![\w.])datetime\.now\("
    assert p.search("x = datetime.now(tz=utc)") and p.search("datetime.now()")
    assert not p.search("mydatetime.now()") and not p.search("x.datetime.now()") and not p.search("datetime_now()")
    q = re.compile(literal_pattern("TODO"))
    assert q.search("# TODO fix") and not q.search("TODOS")
    star = re.compile(literal_pattern("a.*b"))  # regex characters are text here
    assert star.search("a.*b") and not star.search("axxb")


def test_bad_patterns_and_paths_are_refused():
    with pytest.raises(DraftError, match="not a valid regular expression"):
        check_pattern("(")
    with pytest.raises(DraftError, match="empty line"):
        check_pattern("x*")
    for bad in ("../x", "/etc/*", "C:/x", "a/../../b"):
        with pytest.raises(DraftError, match="not inside the project"):
            clean_paths([bad])
    assert clean_paths(["app\\**\\*.py, ./tests/**", ""]) == ["app/**/*.py", "tests/**"]


def test_what_people_type_is_quoted_safely():
    draft = Draft(
        id="odd", description="a: b # c", why="'quotes' and \"more\": yes", body="x", paths=["*.py"], kind="grep",
        pattern="'[: #]'", message="@not-an-alias, {not: a map}", owner="@ana", review_by="2027-06-30",
    )
    meta, body = split_frontmatter(draft.text())
    assert meta["description"] == "a: b # c" and meta["why"] == "'quotes' and \"more\": yes"
    assert meta["enforce"] == {"kind": "grep", "pattern": "'[: #]'", "message": "@not-an-alias, {not: a map}", "mode": "trial"}
    assert meta["paths"] == ["*.py"] and meta["owner"] == "@ana" and str(meta["review_by"]) == "2027-06-30"
    assert body.strip() == "x"


# --- the command, in a script ---


def test_a_script_writes_a_rule_on_trial_that_the_checker_runs(repo, monkeypatch):
    result = run(repo, monkeypatch, "rule", "add", *CLOCK, "--owner", "@ana", "--review-by", "2027-06-30", "--replay", "5")
    assert result.exit_code == 0, result.output
    path = repo.root / ".context/rules/use-clock-now.md"
    meta, _ = split_frontmatter(path.read_text(encoding="utf-8"))
    assert meta["enforce"]["mode"] == "trial" and meta["owner"] == "@ana"
    assert "Saved .context/rules/use-clock-now.md" in result.output
    assert "would have flagged 0 of the last 5 commits" in result.output  # replayed
    commit(repo.root, "Add the rule", {}, 1_800_000_000)
    write(repo.root, "app/auth/login.py", "def login_user(name):\n    return datetime.now()\n")
    assert found(repo) == [("use-clock-now", "app/auth/login.py", 2, True)]


def test_block_makes_a_blocking_rule(repo, monkeypatch):
    assert run(repo, monkeypatch, "rule", "add", *CLOCK, "--block", "--replay", "0").exit_code == 0
    meta, _ = split_frontmatter((repo.root / ".context/rules/use-clock-now.md").read_text(encoding="utf-8"))
    assert "mode" not in meta["enforce"]


def test_dry_run_saves_nothing(repo, monkeypatch):
    result = run(repo, monkeypatch, "rule", "add", *CLOCK, "--dry-run")
    assert result.exit_code == 0 and "Dry run: nothing was saved." in result.output
    assert "id: use-clock-now" in result.output
    assert not (repo.root / ".context").exists()


def test_a_script_is_never_asked_anything(repo, monkeypatch):
    for args, problem in [
        ((), "Say what the rule checks"),
        (("--literal", "x()"), "Give --why"),
        (("--pattern", "foo", "--why", "w"), "Give --message"),
        (("--require", "migrations/**", "--why", "w", "--message", "m"), "Give --paths"),
        (("--literal", "a", "--pattern", "b"), "not both"),
        (("--literal", "x()", "--why", "w", "--review-by", "2027-13-01"), "YYYY-MM-DD"),
        (("no-such-template",), "no template called"),
    ]:
        result = run(repo, monkeypatch, "rule", "add", *args)
        assert result.exit_code == 2, (args, result.output)
        assert problem in result.output, (args, result.output)
    assert not (repo.root / ".context").exists()


def test_never_over_another_rule(repo, monkeypatch):
    write(repo.root, ".context/rules/mine.md", "---\nid: use-clock-now\n---\nMine.\n")
    result = run(repo, monkeypatch, "rule", "add", *CLOCK)
    assert result.exit_code == 2 and "Another rule already has the id 'use-clock-now'" in result.output
    write(repo.root, ".context/rules/use-clock-now.md", "keep me\n")
    result = run(repo, monkeypatch, "rule", "add", *CLOCK)
    assert result.exit_code == 2 and "already exists" in result.output
    assert (repo.root / ".context/rules/use-clock-now.md").read_text(encoding="utf-8") == "keep me\n"


def test_a_change_rule_and_guidance(repo, monkeypatch):
    result = run(repo, monkeypatch, "rule", "add", "--id", "invoice-needs-test", "--paths", "app/billing/**",
                 "--require", "tests/**", "--why", "Billing breaks quietly.", "--message", "Add a test.", "--replay", "0")
    assert result.exit_code == 0, result.output
    assert "require 'tests/**' matches no files yet" in result.output
    result = run(repo, monkeypatch, "rule", "add", "--guidance", "--text", "Money is whole cents.", "--why", "Floats drift.",
                 "--paths", "app/billing/**")
    assert result.exit_code == 0, result.output
    assert "guidance: agents are told, nothing is checked" in result.output
    meta, body = split_frontmatter((repo.root / ".context/rules/money-is-whole-cents.md").read_text(encoding="utf-8"))
    assert "enforce" not in meta and body.strip() == "Money is whole cents."
    commit(repo.root, "Rules", {}, 1_800_000_000)
    write(repo.root, "app/billing/invoice.py", "class Invoice:\n    def total(self):\n        return 1\n")
    assert found(repo) == [("invoice-needs-test", "app/billing/invoice.py", 3, True)]


def test_secrets_are_refused_like_in_build(repo, monkeypatch):
    result = run(repo, monkeypatch, "rule", "add", "--literal", "x()", "--why", "AKIAABCDEFGHIJKLMNOP is our key")
    assert result.exit_code == 2 and "would not be valid" in result.output
    assert not (repo.root / ".context/rules").exists() or not list((repo.root / ".context/rules").iterdir())


def test_paths_that_match_nothing_are_a_warning(repo, monkeypatch):
    result = run(repo, monkeypatch, "rule", "add", *CLOCK[:4], "--paths", "lib/**/*.py", "--why", "w", "--dry-run")
    assert result.exit_code == 0 and "path 'lib/**/*.py' matches no files" in result.output


# --- the command, with a person ---


def test_questions_write_the_rule(repo, monkeypatch):
    answers = "\n".join([
        "1",  # stop a call or text
        "datetime.now()", "app/**/*.py", "clock.now()", "Tests freeze the clock.",
        "",  # keep the suggested id
        "@ana", "",  # owner, no review date
        "y",  # on trial
        "y",  # save
        "n",  # no replay
    ]) + "\n"
    result = run(repo, monkeypatch, "rule", "add", input=answers, interactive=True)
    assert result.exit_code == 0, result.output
    meta, _ = split_frontmatter((repo.root / ".context/rules/use-clock-now.md").read_text(encoding="utf-8"))
    assert meta["paths"] == ["app/**/*.py"] and meta["owner"] == "@ana" and meta["enforce"]["mode"] == "trial"
    assert "review_by" not in meta


def test_saying_no_saves_nothing_and_a_taken_id_is_asked_again(repo, monkeypatch):
    write(repo.root, ".context/rules/use-clock-now.md", "---\nid: use-clock-now\n---\nTaken.\n")
    answers = "\n".join(["1", "datetime.now()", "", "clock.now()", "w", "", "", "", "y", "use-clock-2", "n"]) + "\n"
    result = run(repo, monkeypatch, "rule", "add", input=answers, interactive=True)
    assert result.exit_code == 0, result.output
    assert "already exists" in result.output and "Nothing was saved." in result.output
    assert sorted(p.name for p in (repo.root / ".context/rules").iterdir()) == ["use-clock-now.md"]


def test_cancelling_leaves_no_file(repo, monkeypatch):
    result = run(repo, monkeypatch, "rule", "add", input="1\ndatetime.now()\n", interactive=True)  # input ends: aborted
    assert result.exit_code != 0
    assert not (repo.root / ".context").exists()


def test_invalid_regex_is_asked_again(repo, monkeypatch):
    answers = "\n".join(["2", "(", "foo\\(", "", "Use bar.", "w", "", "", "", "y", "y", "n"]) + "\n"
    result = run(repo, monkeypatch, "rule", "add", input=answers, interactive=True)
    assert result.exit_code == 0, result.output
    assert "not a valid regular expression" in result.output
    assert "pattern: foo\\(" in (repo.root / ".context/rules/no-foo.md").read_text(encoding="utf-8")


# --- templates ---


@pytest.mark.parametrize("template", templates.TEMPLATES, ids=lambda t: t.id)
def test_each_template_catches_its_example_and_passes_its_fix(template, tmp_path, monkeypatch):
    root = tmp_path / "p"
    root.mkdir()
    git(root, "init", "-q")
    commit(root, "start", {"README.md": "x\n", **template.before}, 1_700_000_000)
    project = Project(root.resolve())
    result = run(project, monkeypatch, "rule", "add", template.id, "--block", "--replay", "0")
    assert result.exit_code == 0, result.output
    assert not [line for line in result.output.splitlines() if "Warning" in line and "matches no files yet" not in line]
    commit(root, "rule", {}, 1_700_000_100)
    assert all(text.strip() for text in (template.description, template.why, template.limits, *template.stacks))
    for rel, text in template.bad.items():
        write(root, rel, text)
    assert [v[0] for v in found(project)] == [template.id], template.bad
    git(root, "checkout", "-q", "--", ".")
    git(root, "clean", "-qfd")
    for rel, text in template.good.items():
        write(root, rel, text)
    report = run_plan(make_plan(project, base="HEAD"), lambda _c: False)
    assert not report.result.violations and not report.nothing, template.good


def test_templates_start_on_trial_and_take_your_paths(repo, monkeypatch):
    result = run(repo, monkeypatch, "rule", "add", "no-breakpoints", "--paths", "app/**/*.py", "--replay", "0")
    assert result.exit_code == 0, result.output
    meta, _ = split_frontmatter((repo.root / ".context/rules/no-breakpoints.md").read_text(encoding="utf-8"))
    assert meta["paths"] == ["app/**/*.py"] and meta["enforce"]["mode"] == "trial"


def test_rule_list(repo, monkeypatch):
    result = run(repo, monkeypatch, "rule", "list")
    assert result.exit_code == 0 and "No rules in .context/rules/ yet" in result.output and "tiffinai demo" in result.output
    run(repo, monkeypatch, "rule", "add", *CLOCK, "--owner", "@ana", "--replay", "0")
    write(repo.root, ".context/rules/broken.md", "---\nid: [\n---\nx\n")
    result = run(repo, monkeypatch, "rule", "list")
    assert "use-clock-now" in result.output and "grep, on trial" in result.output and "owner @ana" in result.output
    assert "broken: .context/rules/broken.md" in result.output
    data = json.loads(run(repo, monkeypatch, "rule", "list", "--json").output)
    assert data["rules"][0]["mode"] == "trial" and ".context/rules/broken.md" in data["broken"]
    listed = json.loads(run(repo, monkeypatch, "rule", "list", "--templates", "--json").output)
    assert [t["id"] for t in listed] == [t.id for t in templates.TEMPLATES]
    assert all(t["example"]["violation"] and t["limits"] for t in listed)


def test_template_json_is_the_rule_file(tmp_path):
    """What the website compares with its library is what `rule add` writes."""
    for t in templates.TEMPLATES:
        meta, body = split_frontmatter(Draft.from_template(t).text())
        assert meta["id"] == t.id and meta["paths"] == list(t.paths) and meta["why"] == t.why and body.strip() == t.body
        enforce = meta["enforce"]
        assert enforce["kind"] == t.kind and enforce.get("pattern", "") == t.pattern
        assert enforce.get("require", []) == list(t.require) and enforce["message"] == t.message
        assert yaml.safe_load(yaml.safe_dump(t.to_json())) == t.to_json()


def test_yes_asks_nothing_even_in_a_terminal(repo, monkeypatch):
    result = run(repo, monkeypatch, "rule", "add", "no-breakpoints", "--paths", "app/**/*.py", "-y", "--replay", "0", interactive=True)
    assert result.exit_code == 0, result.output
    assert (repo.root / ".context/rules/no-breakpoints.md").is_file()
    result = run(repo, monkeypatch, "rule", "add", "--literal", "x()", "-y", interactive=True)
    assert result.exit_code == 2 and "Give --why" in result.output
