import pytest
from typer.testing import CliRunner

from tiffinai.chunk import load_chunks
from tiffinai.cli import app
from tiffinai.compile import import_notices, inspect_rules, rule_files, validate
from tiffinai.export import export
from tiffinai.importer import (
    PathIndex,
    MAX_CHUNK_TOKENS,
    apply_import,
    find_sources,
    parse_sections,
    plan_import,
    read_by_itself,
    split_blocks,
)
from tiffinai.scaffold import CORE_TEMPLATE
from tiffinai.text import estimate_tokens

from .conftest import write

runner = CliRunner()

FLAT_CLAUDE_MD = """# App

A small web app with login and billing. Code in `app/`.

- Setup: `pip install -e .`. Run tests: `pytest -q`.
- Sessions (`session.py`) must never be trusted without calling session_expired().
- Store money as integer cents.
  Why: floats lose cents when invoices are summed.
- Module map: `app/auth/login.py` login, `app/billing/invoice.py` invoices.
"""

SECTIONED = """# Project guide

Intro line for the whole project.

## Commands

Run `make test` before you push.

## Database migrations

1. Create the migration with `make migration`.
2. Never edit a migration that is merged.

```sh
# not a heading: this is inside a code fence
make migrate
```

## Big section

Some intro text for the big section.

### First part

""" + "\n".join(f"- First part rule {n} about auth sessions and tokens and other things." for n in range(40)) + """

### Second part

""" + "\n".join(f"- Second part rule {n} about billing and money handling." for n in range(40)) + "\n"


def drafts_by_id(plan):
    return {d.chunk.id: d for d in plan.drafts}


def test_flat_file_splits_bullets_and_fills_core(repo):
    write(repo.root, "CLAUDE.md", FLAT_CLAUDE_MD)
    plan = plan_import(repo)
    assert plan.sources == ["CLAUDE.md"]

    # The opening text and the setup bullet go to core.md, which doesn't exist yet.
    assert "A small web app" in plan.core and "pip install -e ." in plan.core
    assert plan.core.startswith(CORE_TEMPLATE.splitlines()[0])

    by_id = drafts_by_id(plan)
    sessions = by_id["sessions-trusted-without-calling-session"]
    assert sessions.chunk.priority == "must"
    assert sessions.chunk.paths == ["app/auth/session.py"]  # a bare file name resolved to the real file
    assert sessions.chunk.scope == "path"

    money = by_id["store-money-integer-cents"]
    assert money.chunk.why == "floats lose cents when invoices are summed."
    assert "Why" not in money.chunk.body and money.chunk.paths == []

    module_map = by_id["module-map"]
    assert module_map.chunk.type == "concept" and module_map.chunk.priority == "info"
    assert module_map.chunk.paths == []  # it names files to say what they are for; it isn't about changing them
    assert module_map.mentions == ["app/auth/login.py", "app/billing/invoice.py"]


def test_written_chunks_load_and_build(repo):
    write(repo.root, "CLAUDE.md", FLAT_CLAUDE_MD)
    written = apply_import(repo, plan_import(repo))
    assert repo.core_file in written
    chunks, errors = load_chunks(repo.context_dir, repo.root)
    assert errors == []
    assert {c.source.rsplit("/", 1)[0] for c in chunks} == {".context/imported/claude-md"}
    assert [i for i in validate(chunks, repo.tracked_files()) if i.level == "error"] == []
    # scope is written out, so a chunk with no paths is routed, not sent on every task.
    assert all(c.scope == "path" for c in chunks)
    text = (repo.root / ".context/imported/claude-md/store-money-integer-cents.md").read_text()
    assert "# Imported from CLAUDE.md" in text and "Set scope: global" in text
    # One field per line, even with no list in the frontmatter, so a reviewer can read and edit it.
    frontmatter = "\n".join(line for line in text.split("---", 2)[1].splitlines() if not line.startswith("#"))
    assert "{" not in frontmatter and "\nid: store-money-integer-cents\n" in frontmatter and "\npriority: should" in frontmatter
    sessions = (repo.root / ".context/imported/claude-md/sessions-trusted-without-calling-session.md").read_text()
    assert "\npaths: [app/auth/session.py]\n" in sessions and "It names" not in sessions
    module_map = (repo.root / ".context/imported/claude-md/module-map.md").read_text()
    assert "\npaths:" not in module_map and "# It names app/auth/login.py, app/billing/invoice.py, but may not be about" in module_map


def test_sections_split_and_code_fences_are_not_headings(repo):
    write(repo.root, "AGENTS.md", SECTIONED)
    plan = plan_import(repo)
    by_desc = {d.chunk.description: d.chunk for d in plan.drafts}

    assert "## Commands" in plan.core  # a short "Commands" section fits in core.md
    migrations = by_desc["Database migrations"]
    assert migrations.type == "procedure" and migrations.priority == "must"
    assert "# not a heading" in migrations.body

    # The big section is split at its sub-headings, then into parts under the size cap.
    assert "Big section" in by_desc
    parts = [c for d, c in by_desc.items() if d.startswith("Big section: First part")]
    assert len(parts) > 1 and all(estimate_tokens(c.body) <= MAX_CHUNK_TOKENS for c in parts)
    assert by_desc["Big section: First part (part 1)"].id == "big-section-first-part-1"
    assert by_desc["Big section: First part (part 2)"].id == "big-section-first-part-2"
    assert any(d.startswith("Big section: Second part") for d in by_desc)


def test_paths_come_from_prose_not_from_one_bullet_in_a_list(repo):
    write(repo.root, "CLAUDE.md", (
        "## Code style\n\n- Use type hints.\n- Login helpers live in `app/auth/login.py`.\n\n"
        "## Billing\n\nInvoices in `app/billing/invoice.py` are immutable.\n"
    ))
    by_desc = {d.chunk.description: d.chunk for d in plan_import(repo).drafts}
    assert by_desc["Code style"].paths == ["**/*.py"]  # a file named by one rule doesn't scope the others
    assert by_desc["Billing"].paths == ["app/billing/invoice.py"]


NAMED = ["shop/auth.py", "shop/api/orders.py", "shop/api/users.py", "shop/money.py", "tests/conftest.py", "tests/factories.py", "pyproject.toml", "CHANGELOG.md", "bench/speed.py"]


@pytest.mark.parametrize("text, governs", [
    # The file is what the sentence is about.
    ("`auth.py` must never log a password.", ["shop/auth.py"]),
    ("Sessions (`shop/auth.py`) must expire after 30 minutes.", ["shop/auth.py"]),
    ("Amounts in `shop/money.py` are integers, never floats.", ["shop/money.py"]),
    ("The `shop/api/` folder must not import from the web pages.", ["shop/api/**"]),
    ("`shop/auth.py` and `shop/money.py` must have no dependencies.", ["shop/auth.py", "shop/money.py"]),
    ("Everything in shop/api/ returns JSON.", ["shop/api/**"]),
    ("All code under `shop/api/` checks who is asking.", ["shop/api/**"]),
    ("**Auth (`auth.py`):** hash passwords with the slow function.", ["shop/auth.py"]),
    ("`pyproject.toml`: keep the dependencies sorted.", ["pyproject.toml"]),
    # The sentence says when it applies.
    ("In `shop/api/`, give every list a limit.", ["shop/api/**"]),
    ("When you change `shop/money.py`, run the slow tests too.", ["shop/money.py"]),
    ("Run the benchmark `bench/speed.py` before changing `shop/api/orders.py`.", ["shop/api/orders.py"]),
    ("Update `CHANGELOG.md` whenever you change `shop/api/`.", ["shop/api/**"]),
    ("When adding an endpoint to `shop/api/`, declare who may call it.", ["shop/api/**"]),
    # It says to leave the file alone.
    ("Never edit `shop/money.py` by hand.", ["shop/money.py"]),
    ("Don't change `shop/auth.py` or `shop/money.py` without asking.", ["shop/auth.py", "shop/money.py"]),
    ("Sessions (`auth.py`) must expire when the customer signs out.", ["shop/auth.py"]),
    ("Lines wrap: sessions (`auth.py`)\nmust expire.", ["shop/auth.py"]),
])
def test_a_file_a_rule_governs_becomes_its_scope(text, governs):
    assert PathIndex(NAMED).named(text)[0] == governs


@pytest.mark.parametrize("text", [
    "Every behaviour change needs a test; `tests/conftest.py` has a small git repo fixture.",  # this repository's own rule
    "Measure it with `uv run python bench/speed.py`, before and after.",
    "Measure every change with bench/speed.py before you push.",
    "Build test data with the factories in `tests/factories.py`.",
    "Format money with the helpers in `shop/money.py`.",
    "The helpers in `shop/money.py` must be used for every amount.",
    "`shop/money.py` should be preferred over your own rounding.",
    "Look in `shop/api/` first: pagination is there already.",
    "Follow the style of `shop/api/orders.py`.",
    "Use dependency injection, e.g. `shop/api/orders.py`.",
    "Keep endpoints small, such as the ones in `shop/api/orders.py`.",
    "`shop/api/orders.py` is a good example of an endpoint.",
    "In `shop/api/orders.py`, you can see how paging is done.",
    "Add a line to `CHANGELOG.md` when customers notice the change.",
    "Set the version in `pyproject.toml`, commit, and push a tag.",
    "Module map: `shop/auth.py` sign-in, `shop/money.py` amounts.",
    "Make sure `shop/auth.py` is never slower than before.",
    "Use the cache unless `shop/auth.py` is involved.",
    "When writing tests, `tests/factories.py` has what you need.",
    "When writing tests use `tests/factories.py`.",
    "Login helpers live in `shop/auth.py`.",
    "Don't import from `shop/auth.py`.",
    "When you add a setting document it in `pyproject.toml`.",
    "Never change the public API without updating `CHANGELOG.md`.",
    "Every test that needs a customer takes one from `tests/factories.py`.",
    "All amounts are rounded by `shop/money.py`.",
    "Config is in `pyproject.toml`.",
    "`shop/auth.py` can be used without a session.",
    "`tests/conftest.py` is where fixtures go.",
    "Don't repeat what `shop/money.py` does.",
])
def test_a_file_a_rule_only_mentions_does_not_become_its_scope(text):
    governs, mentions = PathIndex(NAMED).named(text)
    assert governs == [] and mentions


def test_governed_and_mentioned_files_in_one_rule_are_told_apart():
    text = "Sessions (`shop/auth.py`) must expire. Test it with the factories in `tests/factories.py`."
    assert PathIndex(NAMED).named(text) == (["shop/auth.py"], ["tests/factories.py"])
    many = " ".join(f"`d/f{n}.py` must be fast." for n in range(9))
    assert PathIndex([f"d/f{n}.py" for n in range(9)]).named(many)[0] == []  # an overview, not a scoped rule


def test_a_heading_that_names_a_file_is_about_it():
    about = PathIndex(NAMED).about
    assert about(("Auth (shop/auth.py)",)) == ["shop/auth.py"] and about(("shop/api/",)) == ["shop/api/**"]
    assert about(("API", "shop/api/orders.py", "Paging")) == ["shop/api/orders.py"]
    for mentioned in (("Use shop/money.py",), ("How shop/money.py works with floats and others",), ("Example: shop/auth.py",)):
        assert about(mentioned) == []


def test_the_output_says_when_the_scope_is_unsure(repo, monkeypatch):
    monkeypatch.chdir(repo.root)
    write(repo.root, "tests/conftest.py", "x = 1\n")
    write(repo.root, "CLAUDE.md", (
        "# App\n\nIntro.\n\n- Every change needs a test; `tests/conftest.py` has a fixture.\n- Sessions (`session.py`) must expire.\n- Keep it small.\n"
    ))
    for args in (["import", "--dry-run"], ["import"]):
        lines = runner.invoke(app, args).output.splitlines()
        test, sessions, small = (next(line for line in lines if word in line) for word in ("needs-test", "sessions", "keep-small"))
        assert "no paths: names tests/conftest.py, but may not be about it" in test
        assert "paths: app/auth/session.py" in sessions and "may not be" not in sessions + small
        assert any("1 rule names files it may not be about" in line and "scope: global" in line for line in lines)


def test_headings_say_which_files_a_rule_is_about():
    files = [
        "shop/core/models.py", "shop/cart/cart.py", "tests/test_cart.py", "shop/web/app.css", "docs/style/a.md",
        *(f"shop/graphql/m{n}.py" for n in range(12)), *(f"shop/cart/migrations/00{n}.py" for n in range(12)),
    ]
    about = PathIndex(files).about
    assert about(("Testing", "Assert precisely")) == ["**/tests/**"]
    assert about(("Code style",)) == about(("Error handling",)) == ["**/*.py"]  # not the docs/style folder
    assert about(("GraphQL", "Versioning")) == ["**/graphql/**"]
    assert about(("Data Migrations", "Backfills", "Steps")) == ["**/migrations/**"]  # from a heading further out
    assert about(("Concurrency", "Schedule work after commit")) == ["**/*.py"]  # not about git commits
    assert about(("CSS",)) == ["**/*.css"]
    for nowhere in (("Commits and PRs",), ("Reviews",), ("Security audits",), ("Shop",), ("Never use SITE_ID",), ()):
        assert about(nowhere) == []  # the last three: the project's own folder, a setting, no heading


def test_languages_and_test_layouts_are_the_repos_own():
    ts = PathIndex([*(f"src/a{n}.ts" for n in range(8)), *(f"src/b{n}.tsx" for n in range(4)), "src/a1.test.ts", "tool.py"])
    assert ts.code_globs == ["**/*.{ts,tsx}"] and ts.test_globs == ["**/*.{test,spec}.{ts,tsx,js,jsx,mjs}"]
    assert PathIndex(["README.md"]).about(("Code style",)) == []


def test_parse_sections_title_and_blocks():
    root, title = parse_sections("# Title\n\nIntro\n\n## A\n\ntext\n---\n## B\n")
    assert title == "Title" and [c.title for c in root.children] == ["A", "B"]
    blocks = split_blocks(["- one", "  more of one", "  - sub", "- two", "", "1. a", "2. b", "", "para"])
    assert [b.kind for b in blocks] == ["item", "item", "steps", "para"]
    assert blocks[0].text == "- one\n  more of one\n  - sub"


def test_rule_files_keep_their_scope(repo):
    write(repo.root, ".cursor/rules/billing.mdc", "---\ndescription: Money rules\nglobs: app/billing/**\nalwaysApply: false\n---\nUse integer cents.\n")
    write(repo.root, ".cursor/rules/style.mdc", "---\ndescription: Style\nalwaysApply: true\n---\nUse type hints.\n")
    write(repo.root, ".claude/rules/auth.md", "---\npaths: [\"app/auth/**\"]\n---\n# Auth sessions\n\nSessions expire after 30 minutes.\n")
    plan = plan_import(repo)
    by_id = drafts_by_id(plan)
    assert by_id["billing"].chunk.paths == ["app/billing/**"]
    assert by_id["billing"].chunk.description == "Money rules"
    assert by_id["billing"].chunk.source == ".context/imported/cursor-rules/billing.md"
    assert by_id["style"].chunk.scope == "global"
    assert by_id["auth"].chunk.paths == ["app/auth/**"] and by_id["auth"].chunk.scope == "path"
    assert by_id["auth"].chunk.description == "Auth sessions"
    assert by_id["auth"].chunk.body == "Sessions expire after 30 minutes."
    assert plan.core == ""  # rule files never go into core.md


def test_a_claude_rule_without_paths_applies_everywhere(repo):
    """As Claude Code reads it: at the start of every session."""
    write(repo.root, ".claude/rules/money.md", "Store amounts as integer cents.\n")
    write(repo.root, "app/.claude/rules/local.md", "Keep it local.\n")
    by_id = drafts_by_id(plan_import(repo))
    assert by_id["money"].chunk.scope == "global" and by_id["local"].chunk.scope == "path"


def test_nested_file_applies_to_its_folder(repo):
    write(repo.root, "app/billing/CLAUDE.md", "- Run `make test-billing` first.\n- Invoices are immutable once sent.\n")
    plan = plan_import(repo)
    assert plan.core == ""  # folder rules don't belong in the always-on core
    assert {tuple(d.chunk.paths) for d in plan.drafts} == {("app/billing/**",)}
    assert {d.chunk.source.rsplit("/", 1)[0] for d in plan.drafts} == {".context/imported/app-billing-claude-md"}


def test_skips_exported_files_and_duplicates(repo):
    write(repo.root, "CLAUDE.md", FLAT_CLAUDE_MD)
    write(repo.root, "AGENTS.md", FLAT_CLAUDE_MD)  # a copy, as many repos keep
    write(repo.root, ".context/rules/own.md", "---\nid: own\n---\nOwn rule.\n")
    export(repo, load_chunks(repo.context_dir, repo.root)[0], ["claude", "cursor", "agents"])
    assert find_sources(repo) == ["CLAUDE.md", "AGENTS.md"]

    plan = plan_import(repo)
    assert all(d.origin.startswith("CLAUDE.md") for d in plan.drafts)
    assert len(plan.duplicates) == 5 and all("same as CLAUDE.md" in d for d in plan.duplicates)
    assert not any("Own rule" in d.chunk.body for d in plan.drafts)  # the exported section was dropped


def test_a_rule_in_two_folders_is_imported_once_for_both(repo):
    rule = "- Invoices are immutable once sent.\n"
    write(repo.root, "app/auth/AGENTS.md", rule)
    write(repo.root, "app/billing/AGENTS.md", rule)
    plan = plan_import(repo)
    [draft] = plan.drafts
    assert draft.chunk.paths == ["app/auth/**", "app/billing/**"] and len(plan.duplicates) == 1
    [path] = apply_import(repo, plan)
    result = inspect_rules(rule_files(repo))
    assert result.chunks[0].paths == draft.chunk.paths and set(result.imports) == {"app/auth/AGENTS.md", "app/billing/AGENTS.md"}
    assert import_notices(repo, result.imports) == []
    write(repo.root, "app/billing/AGENTS.md", "- Invoices can change.\n")  # the second file is followed as the first is
    [notice] = import_notices(repo, result.imports)
    assert "app/billing/AGENTS.md" in notice


@pytest.mark.parametrize("again", ["app/auth/AGENTS.md", "app/billing/AGENTS.md"])
def test_importing_one_of_two_files_again_keeps_the_rule_they_share_for_both(repo, again):
    """It is the command the notice about a changed source gives. What is only from the other file stays as it was edited."""
    shared, both = "- Invoices are immutable once sent.\n", ["app/auth/AGENTS.md", "app/billing/AGENTS.md"]
    for rel, own in zip(both, ("- Sessions end after an hour.\n", "- Totals are in cents.\n")):
        write(repo.root, rel, shared + own)
    apply_import(repo, plan_import(repo))
    other = next(rel for rel in both if rel != again)
    edited = next(d for d in plan_import(repo).drafts if set(d.source_hashes) == {other}).chunk.source
    write(repo.root, edited, (repo.root / edited).read_text(encoding="utf-8").replace("priority: should", "priority: info"))
    write(repo.root, again, (repo.root / again).read_text(encoding="utf-8") + "- Dates are in UTC.\n")
    [notice] = import_notices(repo, inspect_rules(rule_files(repo)).imports)
    assert f"tiffinai import --force -- {again}`" in notice

    plan = plan_import(repo, [again], force=True)
    assert plan.sources == [again] and all(again in line.split(",")[0] for line in plan.duplicates)
    apply_import(repo, plan)
    result = inspect_rules(rule_files(repo))
    assert import_notices(repo, result.imports) == [] and not result.errors
    assert [c.paths for c in result.chunks if "immutable" in c.body] == [["app/auth/**", "app/billing/**"]]
    assert "priority: info" in (repo.root / edited).read_text(encoding="utf-8")

    for order in (both, both[::-1]):
        [draft] = [d for d in plan_import(repo, order, force=True).drafts if "immutable" in d.chunk.body]
        assert sorted(draft.chunk.paths) == ["app/auth/**", "app/billing/**"] and set(draft.source_hashes) == set(both)

    write(repo.root, again, "- Dates are in UTC.\n")  # no longer in this one
    apply_import(repo, plan_import(repo, [again], force=True))
    if again == both[1]:  # its rule file is the first one's; what a file no longer has stays until you delete it
        assert [c.paths for c in inspect_rules(rule_files(repo)).chunks if "immutable" in c.body] == [["app/auth/**"]]


def test_a_repeat_in_a_folder_does_not_narrow_a_rule_without_paths(repo):
    """Written into a file, paths are where a rule applies: a rule from the top of the project keeps having none."""
    rule = "- Use four spaces.\n"
    write(repo.root, "CLAUDE.md", rule)
    write(repo.root, "app/billing/AGENTS.md", rule)
    [draft] = plan_import(repo).drafts
    assert draft.chunk.paths == [] and draft.repeated_in == ["app/billing/**"]
    assert set(draft.source_hashes) == {"CLAUDE.md", "app/billing/AGENTS.md"}


def test_rerun_leaves_reviewed_files_alone(repo):
    write(repo.root, "CLAUDE.md", FLAT_CLAUDE_MD)
    apply_import(repo, plan_import(repo))
    edited = repo.root / ".context/imported/claude-md/module-map.md"
    edited.write_text(edited.read_text().replace("priority: info", "priority: should"))

    again = plan_import(repo)
    assert again.core == "" and all(d.status == "exists" for d in again.drafts)
    assert sum("same as core.md" in d for d in again.duplicates) == 2
    assert apply_import(repo, again) == []
    assert "priority: should" in edited.read_text()

    forced = plan_import(repo, force=True)
    assert all(d.status == "overwrite" for d in forced.drafts)
    apply_import(repo, forced)
    assert "priority: info" in edited.read_text()


def test_existing_core_is_never_replaced(repo):
    write(repo.root, ".context/core.md", "# Core\nOur own core.\n")
    write(repo.root, "CLAUDE.md", FLAT_CLAUDE_MD)
    plan = plan_import(repo)
    assert plan.core == ""
    assert {"project-overview", "setup"} <= set(drafts_by_id(plan))
    apply_import(repo, plan)
    assert repo.core_text() == "# Core\nOur own core.\n"


def test_cli_import_then_build(repo, monkeypatch):
    monkeypatch.chdir(repo.root)
    write(repo.root, "CLAUDE.md", FLAT_CLAUDE_MD)
    r = runner.invoke(app, ["import", "--dry-run"])
    assert r.exit_code == 0, r.output
    assert "Dry run" in r.output and "paths: app/auth/session.py" in r.output
    assert not (repo.root / ".context").exists()

    r = runner.invoke(app, ["import"])
    assert r.exit_code == 0, r.output
    assert "Wrote 4 file(s)" in r.output  # three chunks and core.md
    r = runner.invoke(app, ["build"])
    assert r.exit_code == 0, r.output
    assert "Indexed 3 chunks" in r.output
    r = runner.invoke(app, ["route", "fix session timeout", "-f", "app/auth/session.py"])
    assert "session_expired()" in r.output


def test_cli_import_named_file_and_nothing_found(repo, monkeypatch):
    monkeypatch.chdir(repo.root)
    r = runner.invoke(app, ["import"])
    assert r.exit_code == 1 and "Nothing to import" in r.output
    r = runner.invoke(app, ["import", "missing.md"])
    assert r.exit_code == 1 and "not found" in r.output
    write(repo.root, "docs/ai.md", "## Testing\n\nUse pytest.\n")
    r = runner.invoke(app, ["import", "docs", "--dry-run"])
    assert r.exit_code == 0 and "Sources: docs/ai.md" in r.output


@pytest.mark.parametrize("claude, text, read", [
    ("CLAUDE.md", "@my pay/AGENTS.md", False),  # Claude Code needs the space escaped
    ("CLAUDE.md", "Notes.\n\n@my\\ pay/AGENTS.md\n", True),
    ("CLAUDE.md", "@./my\\ pay/../my\\ pay/AGENTS.md", True),
    ("my pay/CLAUDE.md", "@AGENTS.md", True),
    ("my pay/CLAUDE.md", "@../AGENTS.md", False),
    ("my pay/.claude/CLAUDE.md", "@../AGENTS.md", True),
    ("other/CLAUDE.md", "Notes.", True),  # says nothing about this folder
])
def test_which_agents_md_claude_code_reads_by_itself(claude, text, read):
    rel = "my pay/AGENTS.md"
    assert read_by_itself("claude", rel, {rel: "Rules.", claude: text}) is read
    assert not read_by_itself("codex", rel, {rel: "Rules.", claude: text})
