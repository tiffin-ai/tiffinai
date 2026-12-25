"""`tiffinai suggest`: checks an agent drafts from a project's own instructions, tested before anyone is offered them."""

import json

import pytest
from typer.testing import CliRunner

from tests.conftest import commit, git, write
from tiffinai import suggest
from tiffinai.cli import app
from tiffinai.project import Project
from tiffinai.replay import replay

RULES = """# Shop

- **Never** use `print()` in app code;
  use the logger.
- When you change `app/models.py`, add a migration.
- Do not touch `vendor/`.
- Keep functions small.
"""
NO_PRINT = {
    "id": "no-print",
    "quote": "Never use `print()` in app code; use the logger.",
    "literal": "print()",
    "paths": ["app/**/*.py"],
    "message": "Use the logger.",
    "bad": ["    print(total)"],
    "good": ["    log.info(total)"],
}
MIGRATION = {
    "id": "models-need-migration",
    "quote": "When you change `app/models.py`, add a migration.",
    "paths": ["app/models.py"],
    "pattern": r"= Field\(",
    "require": ["migrations/**"],
    "message": "Add a migration.",
    "bad": ["    name = Field()"],
    "good": ["    def total(self):"],
}
VENDOR = {"id": "vendor-frozen", "quote": "Do not touch `vendor/`.", "frozen": True, "paths": ["vendor/**"], "message": "vendor/ is not edited here."}


@pytest.fixture
def shop(tmp_path) -> Project:
    root = tmp_path / "shop"
    root.mkdir()
    git(root, "init", "-q")
    commit(root, "Start", {"CLAUDE.md": RULES, "app/cart.py": "total = 1\n", "app/models.py": "class Cart:\n    pass\n",
                           "vendor/lib.py": "lib = 1\n", "migrations/0001.py": "one = 1\n"}, 1_700_000_000)
    commit(root, "Debug the cart", {"app/cart.py": "total = 1\nprint(total)\n"}, 1_700_000_100)
    commit(root, "Name the cart", {"app/models.py": "class Cart:\n    name = Field()\n"}, 1_700_000_200)
    commit(root, "Patch the library", {"vendor/lib.py": "lib = 2\n"}, 1_700_000_300)
    return Project(root.resolve())


def drafts(*checks: dict, guidance: list | None = None) -> str:
    return json.dumps({"checks": list(checks), "guidance": guidance or []})


def run(project: Project, monkeypatch, *args: str, input: str | None = None):
    monkeypatch.chdir(project.root)
    return CliRunner().invoke(app, list(args), input=input)


def problem(project: Project, draft: dict) -> str:
    [one] = suggest.test_drafts(project, drafts(draft), n=0).checks
    return one.problem


def test_the_brief_names_the_instructions_and_writes_nothing(shop, monkeypatch):
    before = git_status(shop)
    out = run(shop, monkeypatch, "suggest")
    assert out.exit_code == 0
    assert "- CLAUDE.md (about" in out.output and "Checked already: nothing" in out.output
    assert "wait for the answer" in out.output
    assert git_status(shop) == before


def git_status(project: Project) -> str:
    from tiffinai.project import run_git

    return run_git(project.root, "status", "--porcelain", "--ignored")


def test_the_example_in_the_brief_is_accepted(tmp_path):
    """An agent copies the format from the example, so the example must pass its own tests."""
    root = tmp_path / "p"
    root.mkdir()
    git(root, "init", "-q")
    commit(root, "Start", {"AGENTS.md": "\n".join(f"- {e['quote']}" for e in suggest.EXAMPLE), "src/a.ts": "a\n", "src/b.tsx": "b\n",
                           "db/schema.sql": "x\n", "backup/tables.go": "x\n", "third_party/x.c": "x\n"}, 1_700_000_000)
    project = Project(root.resolve())
    text = suggest.brief(project, suggest.instruction_files(project))
    result = suggest.test_drafts(project, text.split("```json\n")[1].split("\n```")[0])
    assert [s.problem for s in result.checks] == ["", "", ""]
    assert [s.warnings for s in result.checks] == [[], [], []]


def test_no_instructions_is_said_plainly(repo, monkeypatch):
    out = run(repo, monkeypatch, "suggest")
    assert out.exit_code == 0 and "no instructions for agents" in out.output and "tiffinai rule add" in out.output


def test_the_same_instructions_twice_are_listed_once_and_copilots_count(shop):
    write(shop.root, "AGENTS.md", RULES)
    write(shop.root, ".github/copilot-instructions.md", "Use tabs.\n")
    assert list(suggest.instruction_files(shop)) == ["CLAUDE.md", ".github/copilot-instructions.md"]


def test_drafts_go_where_git_does_not_see_them(shop, monkeypatch):
    assert not suggest.drafts_file(shop).startswith(str(shop.root.as_posix()))  # before init: a temporary folder
    run(shop, monkeypatch, "init", "--no-hooks", "--no-mcp")
    assert suggest.drafts_file(shop) == ".tiffinai/drafts.json"
    write(shop.root, ".tiffinai/drafts.json", "{}")
    assert "drafts.json" not in git_status(shop)


def test_good_drafts_are_tried_on_past_commits_and_nothing_is_saved(shop, monkeypatch):
    before = git_status(shop)
    text = drafts(NO_PRINT, MIGRATION, VENDOR, guidance=[{"quote": "Keep functions small.", "reason": "judgment"}])
    out = run(shop, monkeypatch, "suggest", "--drafts", "-", input=text)
    assert out.exit_code == 0, out.output
    assert "3 checks ready to offer. Nothing was saved." in out.output
    assert "Debug the cart" in out.output and "app/cart.py:2: print(total)" in out.output
    assert "Name the cart" in out.output and "Patch the library" in out.output  # a line edited in place in a frozen file
    assert "1 rule stays guidance" in out.output
    assert git_status(shop) == before


@pytest.mark.parametrize("change, said", [
    ({"quote": "Always write the tests first, before the code."}, "is not in the project's instructions"),
    ({"quote": "Never"}, "too short"),
    ({"quote": ""}, "Give `quote`"),
    ({"bad": ["log.info(total)"]}, "misses its own `bad`"),
    ({"good": ["print(1)"]}, "flags its own `good`"),
    ({"bad": []}, "Give `bad`"),
    ({"literal": "", "pattern": "("}, "not a valid regular expression"),
    ({"pattern": "print"}, "Give one of"),
    ({"literal": ""}, "Say what to check"),
    ({"paths": []}, "Give `paths`"),
    ({"paths": ["src/**/*.ts"]}, "No file of the project matches"),
    ({"paths": ["../other/**"]}, "not inside the project"),
    ({"paths": ["app/**/*.py", "!app/tests/**"]}, "paths can't leave files out"),
    ({"message": ""}, "Say what to do instead"),
    ({"id": "No Print"}, "can't be a rule id"),
    ({"id": ["a", "b"]}, "`id` must be one text"),
    ({"cmd": "rm -rf ."}, "Unknown field: cmd"),
    ({"paths": [1]}, "`paths` must be a text"),
])
def test_a_draft_that_cannot_be_trusted_is_refused_with_the_reason(shop, change, said):
    assert said in problem(shop, {**NO_PRINT, **change})


def test_the_quote_may_differ_in_line_breaks_and_emphasis_but_not_in_words(shop):
    assert problem(shop, {**NO_PRINT, "quote": "never use print() in app code; use the logger"}) == ""
    assert "is not in" in problem(shop, {**NO_PRINT, "quote": "never use print() in test code; use the logger"})
    assert "is not in" in problem(shop, {**NO_PRINT, "quote": "ever use print() in app code"})  # part of a word


def test_a_change_draft_without_a_pattern_needs_no_examples(shop):
    plain = {k: v for k, v in MIGRATION.items() if k not in ("pattern", "bad", "good")}
    assert problem(shop, plain) == ""


def test_what_a_change_asks_for_may_not_exist_yet(shop):
    [one] = suggest.test_drafts(shop, drafts({**MIGRATION, "require": ["changes/**"]}), n=0).checks
    assert not one.problem and one.warnings == ["require 'changes/**' matches no files yet"]


def test_only_the_picked_drafts_are_saved_and_on_trial(shop, monkeypatch):
    write(shop.root, "d.json", drafts(NO_PRINT, MIGRATION, VENDOR))
    out = run(shop, monkeypatch, "suggest", "--drafts", "d.json", "--add", "no-print", "--add", "vendor-frozen")
    assert out.exit_code == 0, out.output
    folder = shop.root / ".context" / "rules"
    assert sorted(p.name for p in folder.iterdir()) == ["no-print.md", "vendor-frozen.md"]
    rule = (folder / "no-print.md").read_text(encoding="utf-8")
    assert "mode: trial" in rule and "From CLAUDE.md." in rule and "CLAUDE.md says:" in rule

    write(shop.root, "app/new.py", "print(1)\n")
    write(shop.root, "vendor/lib.py", "lib = 3\n")
    checked = run(shop, monkeypatch, "check")
    assert checked.exit_code == 0  # on trial: nothing is blocked
    assert "app/new.py:1: [no-print] Use the logger." in checked.output and "[vendor-frozen]" in checked.output


def test_adding_is_all_or_nothing(shop, monkeypatch):
    write(shop.root, "d.json", drafts(NO_PRINT, {**VENDOR, "quote": "Do not touch the vendored code at all."}))
    for ids, said in ((["no-print", "vendor-frozen"], "vendor-frozen can't be added"), (["no-print", "nope"], "There is no draft called 'nope'")):
        out = run(shop, monkeypatch, "suggest", "--drafts", "d.json", *(x for i in ids for x in ("--add", i)))
        assert out.exit_code == 2 and said in out.output
        assert not (shop.root / ".context").exists()


def test_a_failed_save_takes_the_others_back(shop, monkeypatch):
    real = suggest.save

    def second_fails(project, draft):
        if draft.id == "vendor-frozen":
            raise OSError("disk full")
        return real(project, draft)

    monkeypatch.setattr(suggest, "save", second_fails)
    with pytest.raises(suggest.SuggestError, match="Nothing was added: disk full"):
        suggest.add(shop, drafts(NO_PRINT, VENDOR), ["no-print", "vendor-frozen"])
    assert not list((shop.root / ".context" / "rules").glob("*.md"))


def test_a_rule_that_is_there_already_is_not_offered_again(shop):
    suggest.add(shop, drafts(NO_PRINT), ["no-print"])
    assert "already exists" in problem(shop, NO_PRINT)
    assert "The rule no-print checks this already" in problem(shop, {**NO_PRINT, "id": "print-again"})
    assert "Checked already: no-print" in suggest.brief(shop, suggest.instruction_files(shop))


def test_two_drafts_with_one_id(shop):
    result = suggest.test_drafts(shop, drafts(NO_PRINT, {**VENDOR, "id": "no-print"}), n=0)
    assert [s.problem for s in result.checks] == ["", "Another draft has this id."]


def test_a_check_that_fires_often_is_pointed_out(shop, monkeypatch):
    for k in range(4):
        commit(shop.root, f"More {k}", {f"app/m{k}.py": "print(1)\n"}, 1_700_001_000 + k)
    out = run(shop, monkeypatch, "suggest", "--drafts", "-", input=drafts(NO_PRINT))
    assert "That is often." in out.output and "and 2 more commits" in out.output


@pytest.mark.parametrize("text, said", [
    ("not json", "not valid JSON"), ("{}", 'a list called "checks"'), ('{"checks": ["x"]}', 'a list called "checks"'),
    ('{"checks": [], "guidance": "x"}', '"guidance" must be a list'), (json.dumps([{}] * 51), "too many"),
])
def test_unreadable_drafts(shop, monkeypatch, text, said):
    out = run(shop, monkeypatch, "suggest", "--drafts", "-", input=text)
    assert out.exit_code == 2 and said in out.output


def test_no_drafts_is_a_fine_answer(shop, monkeypatch):
    out = run(shop, monkeypatch, "suggest", "--drafts", "-", input=drafts(guidance=["Keep functions small."]))
    assert out.exit_code == 0 and "No check to offer" in out.output and "--add" not in out.output


def test_add_needs_the_drafts_and_a_missing_file_is_an_error(shop, monkeypatch):
    assert "--add goes with --drafts" in run(shop, monkeypatch, "suggest", "--add", "x").output
    assert run(shop, monkeypatch, "suggest", "--drafts", "nowhere.json").exit_code == 2


def test_control_characters_in_a_draft_do_not_reach_the_terminal(shop, monkeypatch):
    out = run(shop, monkeypatch, "suggest", "--drafts", "-", input=drafts({**NO_PRINT, "id": "\x1b[2Jx"}, guidance=["\x1b[31mred"]))
    assert "\x1b" not in out.output


def test_init_check_and_rule_list_point_to_it_only_with_instructions(shop, repo, monkeypatch):
    for project, said in ((shop, True), (repo, False)):
        started = run(project, monkeypatch, "init", "--no-hooks", "--no-mcp").output
        assert ("tiffinai suggest" in started) is said
        write(project.root, "app/x.py", "x = 1\n")
        assert ("tiffinai suggest" in run(project, monkeypatch, "check").output) is said


def test_files_and_commits_read_once_give_the_same_replay(shop):
    app = {**NO_PRINT, "id": "no-total", "literal": "total", "bad": ["total = 1"], "good": ["x = 1"]}
    result = suggest.test_drafts(shop, drafts(NO_PRINT, app, MIGRATION, VENDOR))
    for s in result.checks:
        alone = replay(shop, s.chunk, 200)
        if s.id == "vendor-frozen":  # every line of a frozen file matches, so the count says nothing
            assert (s.past.today, alone.today) == (0, 1)
            s.past.today, s.past.today_files = alone.today, alone.today_files
        assert s.past == alone
    assert [s.past.today for s in result.checks[:2]] == [1, 2]
