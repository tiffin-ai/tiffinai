"""Vague prompts get no guesses: no map from loose word matches, no rules pulled in by one common word."""

from tiffinai.chunk import load_chunks
from tiffinai.history import MAX_MENTIONS, code_search, code_words, learn, task_map
from tiffinai.importer import is_pointer, plan_import
from tiffinai.index import Index
from tiffinai.route import build_context
from tiffinai.project import run_git
from tiffinai.text import shares_enough

from .conftest import commit, write

T = 1_700_000_000
VAGUE = "you have access to my jira tickets you can start working on the remaining parts of it"


def test_code_search_uses_code_like_words_only():
    files = {"app/knowledge/inventory.py", "app/main.py"}
    assert code_words(VAGUE, files) == []  # "access", "remaining", "parts" are everyday words
    assert code_words("fix the inventory sync", files) == ["inventory"]  # names a file here
    assert code_words("seller_car breaks in extractTurnParts", files) == ["seller_car", "extractTurnParts"]
    assert code_words("rename `helper` everywhere", files) == ["helper"]  # in backticks: meant as code


def test_code_search_finds_what_is_in_the_files_now(repo):
    """It searches git's stored copy, for speed, but must give what searching the files themselves would."""
    commit(repo.root, "Use the Token_Store", {f"app/{n}.py": "token_store = 1\n" for n in ("kept", "edited", "gone")}, T + 5 * 86400)
    write(repo.root, "app/edited.py", "nothing = 1\n")  # no longer mentions it
    write(repo.root, "app/auth/login.py", "TOKEN_STORE = 2\n")  # now does, in other letters
    (repo.root / "app/billing/invoice.py").write_bytes(b"token_store\0")  # binary: never searched
    (repo.root / "app/gone.py").unlink()
    found = code_search(repo, "fix token_store", set(repo.tracked_files()))
    assert set(found) == {"app/kept.py", "app/auth/login.py"} == set(run_git(repo.root, "grep", "-lIiF", "token_store").splitlines())


def test_code_search_drops_words_that_are_everywhere(repo):
    def add(n):
        commit(repo.root, f"Add file {n}", {f"many/f{n}.py": "common_name = 1\n"}, T + (6 + n) * 86400)

    for n in range(MAX_MENTIONS):
        add(n)
    search = lambda: code_search(repo, "rename common_name and session_expired", set(repo.tracked_files()))  # noqa: E731
    assert len(search()) == MAX_MENTIONS + 1
    add(MAX_MENTIONS)
    assert search() == {"app/auth/session.py": ["session_expired"]}  # one file too many: the word says nothing


def test_shares_enough():
    assert shares_enough("session timeout in login", "Fix login timeout", "Fix login timeout")
    assert shares_enough("update the invoice", "body", "Add invoice totals")  # one word, in the title
    assert shares_enough("change seed", "body", "Tidy up server/src/db/seed.ts")  # one word, a file name
    assert not shares_enough(VAGUE, "Clean up the remaining parts of billing", "Tidy billing")


def test_vague_prompt_gets_no_map(repo):
    # A commit that mentions one of the prompt's words in passing: before, that alone made a map.
    commit(repo.root, "Tidy billing module\n\nCleans up the remaining parts of billing.", {"app/billing/invoice.py": "class Invoice:\n    y = 2\n"}, T + 5 * 86400)
    with Index(repo.db_path) as index:
        learn(repo, index)
        assert task_map(repo, index, VAGUE) == []
        top = [e.path for e in task_map(repo, index, "session timeout in login")][:2]
        assert set(top) == {"app/auth/session.py", "app/auth/login.py"}  # a real task still gets its map



def test_a_prompt_that_only_goes_on_gets_no_map(repo):
    """Words such as "keep" or "better" are in real commit subjects; alone in a prompt, they say only to go on."""
    commit(repo.root, "Keep going with the login form, and make the session handling better", {"app/auth/login.py": "x = 3\n"}, T + 5 * 86400)
    with Index(repo.db_path) as index:
        learn(repo, index)
        for prompt in ("keep going", "carry on", "do the above", "make it better", "ok go ahead, next one", "finish the remaining parts"):
            assert task_map(repo, index, prompt) == [], prompt
        assert task_map(repo, index, "keep the login form working")  # one word that names something is enough

DECISIONS = """---
id: decisions
description: Decisions in force
scope: path
---
| D7 | Behaviour packs live in Langfuse prompts (8 parts + a release that pins them) |
"""

PACKS = """---
id: packs
description: Behaviour packs
scope: path
---
Edit packs in Langfuse; the release pins its parts.
"""


def test_one_common_word_does_not_pull_in_a_rule(repo):
    write(repo.root, ".context/rules/decisions.md", DECISIONS)
    write(repo.root, ".context/rules/packs.md", PACKS)
    write(repo.root, ".context/core.md", "# Core\n")
    chunks, _ = load_chunks(repo.context_dir, repo.root)
    with Index(repo.db_path) as index:
        index.replace_chunks(chunks)
        learn(repo, index)
        vague = build_context(repo, index, VAGUE)
        about_packs = build_context(repo, index, "release the behaviour packs")
    assert vague.picked == [] and vague.map == []
    # "packs" is in one's description; the other's D7 row shares "behaviour", "packs" and "release".
    assert {p.chunk.id for p in about_packs.picked} == {"packs", "decisions"}


def test_import_skips_lines_that_only_point_to_another_file(repo):
    write(repo.root, "CLAUDE.md", "All agent guidance for this repo lives in **[AGENTS.md](AGENTS.md)**. Read it first.\n")
    write(repo.root, "AGENTS.md", (
        "# Agents\n\nCanonical guide for AI coding agents (Claude Code, Codex, Cursor) in this repo. "
        "Read it before changing files.\n\n## Testing\n\nRun `make test` before you push.\n"
    ))
    plan = plan_import(repo)
    assert len(plan.pointers) == 2
    assert "Read it" not in plan.core and "make test" in plan.core
    assert not any("Read it" in d.chunk.body for d in plan.drafts)


def test_is_pointer_leaves_real_guidance_alone():
    assert is_pointer("See AGENTS.md for everything.")
    assert not is_pointer("Run `make test` before you push; CI runs the same command.")
    assert not is_pointer("Keep AGENTS.md and CLAUDE.md in sync when you change commands. " * 6)  # long: real content


def test_build_warns_about_old_init_samples(repo, monkeypatch):
    from typer.testing import CliRunner

    from tiffinai.cli import app
    from tiffinai.scaffold import EXAMPLE_RULE

    monkeypatch.chdir(repo.root)
    write(repo.root, ".context/rules/example-small-functions.md", EXAMPLE_RULE)  # how older init named it
    r = CliRunner().invoke(app, ["build"])
    assert r.exit_code == 0 and "sample from `tiffinai init`" in r.output


def test_instruction_files_never_go_on_the_map(repo):
    commit(repo.root, "Document the session timeout", {"CLAUDE.md": "Sessions time out.\n", "app/auth/session.py": "def create_session(u):\n    return u\n\ndef session_expired():\n    return 1\n"}, T + 5 * 86400)
    with Index(repo.db_path) as index:
        learn(repo, index)
        paths = [e.path for e in task_map(repo, index, "session timeout in login")]
    assert "app/auth/session.py" in paths and "CLAUDE.md" not in paths  # the agent already has CLAUDE.md


LOGIN_RULE = """---
id: names-rule
description: Name handling
paths: ["app/auth/login.py"]
---
Always normalise user names.
"""

SESSION_RULE = """---
id: expiry-rule
description: Expiry handling
paths: ["app/auth/session.py"]
---
Never trust an expired token.
"""


def test_only_the_maps_best_guesses_bring_their_rules(repo, monkeypatch):
    import tiffinai.route as route
    from tiffinai.route import select_rules

    write(repo.root, ".context/rules/login.md", LOGIN_RULE)
    write(repo.root, ".context/rules/session.md", SESSION_RULE)
    chunks, _ = load_chunks(repo.context_dir, repo.root)
    with Index(repo.db_path) as index:
        index.replace_chunks(chunks)
        learn(repo, index)
        # A file the task names (or the agent edited) counts fully; a guessed file ranks lower.
        named, _ = select_rules(chunks, index, "tidy up", ["app/auth/login.py"], 1500)
        guessed, _ = select_rules(chunks, index, "tidy up", [], 1500, likely=["app/auth/login.py"])
        assert [(p.chunk.id, p.score) for p in named] == [("names-rule", 8.0)]
        assert [(p.chunk.id, p.score) for p in guessed] == [("names-rule", 6.0)]
        assert "near the top of the map" in guessed[0].why

        # Both files are on the map; with room for one guess, only the top file's rule comes along.
        # (The rules share no words with the task, so only their paths can bring them in.)
        monkeypatch.setattr(route, "MAP_FILES_FOR_RULES", 1)
        context = build_context(repo, index, "session timeout in login")
    top = context.map[0].path
    assert {e.path for e in context.map[:2]} == {"app/auth/login.py", "app/auth/session.py"}
    assert [p.chunk.paths[0] for p in context.picked] == [top]
