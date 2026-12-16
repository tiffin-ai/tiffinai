import io
import json

from typer.testing import CliRunner

from tiffinai.cli import app
from tiffinai.history import learn, refresh, task_map
from tiffinai.hooks import prompt_hook
from tiffinai.index import Index
from tiffinai.settings import set_map_with_prompts

from .conftest import commit, git

runner = CliRunner()
T = 1_700_000_000
# A file only the history can find: its text shares no words with the task.
REFUND = {"app/billing/refund.py": "def give_back(amount):\n    return amount\n"}


def test_refresh_reads_only_new_commits(repo):
    with Index(repo.db_path) as index:
        assert refresh(repo, index) == 5  # nothing learned yet: learns everything
        assert refresh(repo, index) == 0  # already current

        commit(repo.root, "Add refund handling to billing", {**REFUND, "app/billing/invoice.py": "class Invoice:\n    pass\n"}, T + 5 * 86400)
        commit(repo.root, "Fix refund handling rounding", {"app/billing/refund.py": "def give_back(a):\n    return round(a)\n", "app/billing/invoice.py": "class Invoice:\n    x = 1\n"}, T + 6 * 86400)
        assert refresh(repo, index) == 2
        assert index.commit_count() == 7
        # Co-change is recomputed over the whole history, so the new pair shows up.
        assert ("app/billing/invoice.py", 2) in index.neighbours("app/billing/refund.py")
        paths = [e.path for e in task_map(repo, index, "refund handling in billing")]
        assert set(paths[:2]) == {"app/billing/refund.py", "app/billing/invoice.py"}


def test_rewritten_history_is_learned_again(repo):
    with Index(repo.db_path) as index:
        learn(repo, index)
        git(repo.root, "commit", "--amend", "-q", "-m", "Update the docs guide")  # HEAD is no longer a descendant
        assert refresh(repo, index) == 5
        assert index.get_meta("learned_head") == git_head(repo)
        assert any(h.subject == "Update the docs guide" for h in index.search_commits("docs guide"))


def git_head(repo) -> str:
    import subprocess

    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo.root, capture_output=True, text=True).stdout.strip()


def test_prompt_hook_sees_new_commits_without_learn(repo, monkeypatch):
    monkeypatch.chdir(repo.root)
    assert runner.invoke(app, ["init"]).exit_code == 0
    set_map_with_prompts(repo, True)
    commit(repo.root, "Add refund handling to billing", REFUND, T + 5 * 86400)

    out = io.StringIO()
    prompt_hook(io.StringIO(json.dumps({"prompt": "refund handling for billing", "cwd": str(repo.root)})), out)
    context = json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"]
    assert "app/billing/refund.py" in context


def test_init_builds_and_the_first_map_learns(repo, monkeypatch):
    monkeypatch.chdir(repo.root)
    r = runner.invoke(app, ["init"])
    assert r.exit_code == 0, r.output
    assert "Checks                     none yet" in r.output  # samples don't load
    with Index(repo.db_path) as index:
        assert index.commit_count() == 0
    assert runner.invoke(app, ["route", "session timeout in login", "--no-map"]).exit_code == 0
    with Index(repo.db_path) as index:
        assert index.commit_count() == 0
    r = runner.invoke(app, ["map", "session timeout in login"])  # no build or learn needed
    assert r.exit_code == 0 and "app/auth/session.py" in r.output and "read 5 commits from git history" in r.output

    commit(repo.root, "Add refund handling to billing", REFUND, T + 5 * 86400)
    r = runner.invoke(app, ["map", "refund handling for billing"])
    assert "read 1 commit from git history" in r.output and "app/billing/refund.py" in r.output
