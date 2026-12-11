from tiffinai.history import count_cochange, learn, read_history, task_map
from tiffinai.index import Index


def test_read_history(repo):
    commits = read_history(repo)
    assert len(commits) == 5
    assert commits[0]["subject"] == "Update docs"
    assert set(commits[-1]["files"]) == {"app/auth/login.py", "app/auth/session.py", "README.md"}


def test_cochange_counts_pairs_seen_twice():
    commits = [{"files": ["a", "b"]}, {"files": ["a", "b", "c"]}, {"files": ["c"]}]
    assert count_cochange(commits) == {("a", "b"): 2, ("b", "a"): 2}


def test_task_map_ranks_files_from_similar_changes(repo):
    with Index(repo.db_path) as ix:
        assert learn(repo, ix) == 5
        entries = task_map(repo, ix, "users get logged out: session timeout in login", k=5, now=1_700_500_000)
    paths = [e.path for e in entries]
    assert set(paths[:2]) == {"app/auth/login.py", "app/auth/session.py"}
    assert "docs/guide.md" not in paths
    top = entries[0]
    assert any("similar past change" in r for r in top.reasons)
    session = next(e for e in entries if e.path == "app/auth/session.py")
    assert "session_expired" in session.symbols


def test_task_map_respects_before_ts(repo):
    with Index(repo.db_path) as ix:
        learn(repo, ix)
        entries = task_map(repo, ix, "invoice totals", before_ts=1_700_000_000 + 86400, now=1_700_500_000)
    # The billing commit happened after the cutoff, so history can't point at it;
    # only code search may find the file.
    for e in entries:
        if e.path == "app/billing/invoice.py":
            assert not any("similar past change" in r for r in e.reasons)


def test_task_map_uses_code_search_without_history(repo):
    with Index(repo.db_path) as ix:  # nothing learned
        entries = task_map(repo, ix, "Invoice total is wrong", now=1_700_500_000)
    assert entries and entries[0].path == "app/billing/invoice.py"
    assert "mentions" in entries[0].reasons[0]
