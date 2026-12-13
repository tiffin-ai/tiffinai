from typer.testing import CliRunner

from tiffinai.chunk import load_chunks
from tiffinai.cli import app
from tiffinai.compile import validate
from tiffinai.export import export
from tiffinai.importer import (
    PathIndex,
    MAX_CHUNK_TOKENS,
    apply_import,
    find_sources,
    parse_sections,
    plan_import,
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
    assert module_map.chunk.paths == ["app/auth/login.py", "app/billing/invoice.py"]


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
    assert "{" not in text and "\nid: store-money-integer-cents\n" in text and "\npriority: should\n" in text
    module_map = (repo.root / ".context/imported/claude-md/module-map.md").read_text()
    assert "\npaths: [app/auth/login.py, app/billing/invoice.py]\n" in module_map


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
    assert by_id["auth"].chunk.paths == ["app/auth/**"]
    assert by_id["auth"].chunk.description == "Auth sessions"
    assert by_id["auth"].chunk.body == "Sessions expire after 30 minutes."
    assert plan.core == ""  # rule files never go into core.md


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
