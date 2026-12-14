import json

from typer.testing import CliRunner

from tiffinai.cli import app
from tiffinai.evaluate import score_map
from tiffinai.history import learn
from tiffinai.index import Index

from .conftest import commit

runner = CliRunner()
T = 1_700_000_000


def test_scores_past_changes_from_earlier_history(repo):
    with Index(repo.db_path) as index:
        learn(repo, index)
        score = score_map(repo, index, n=10)
    # Commits that only added new files (invoice, docs) and the first commit have nothing to find.
    assert [c.subject for c in score.cases] == [
        "Fix session timeout bug in login flow",
        "Fix login redirect after session expiry",
    ]
    assert all(c.files == ["app/auth/login.py", "app/auth/session.py"] for c in score.cases)
    assert score.recall == 1.0 and score.hit_rate == 1.0


def test_a_change_cannot_see_itself(repo):
    # The only trace of "zebra" is this change: its message, and the text it adds. The map must
    # not use either, or it would find docs/guide.md for free.
    commit(repo.root, "Rename zebra helper", {"docs/guide.md": "Guide\nzebra helper\n"}, T + 5 * 86400)
    with Index(repo.db_path) as index:
        learn(repo, index)
        score = score_map(repo, index, n=10)
    zebra = next(c for c in score.cases if c.subject == "Rename zebra helper")
    assert zebra.files == ["docs/guide.md"]
    assert zebra.found == [] and zebra.baseline_found == []


def test_cli_eval_map(repo, monkeypatch):
    monkeypatch.chdir(repo.root)
    r = runner.invoke(app, ["labs", "eval", "map"])
    assert r.exit_code == 1 and "No index yet" in r.output
    assert runner.invoke(app, ["learn"]).exit_code == 0

    r = runner.invoke(app, ["labs", "eval", "map"])
    assert r.exit_code == 0, r.output
    assert "Map scored on 2 past changes" in r.output and "commit subject" in r.output
    assert "Tiffin AI map, top 8" in r.output and "100.0%" in r.output

    r = runner.invoke(app, ["labs", "eval", "map", "--json", "--full-message", "-k", "1"])
    data = json.loads(r.output)
    assert data["summary"]["k"] == 1 and data["summary"]["full_message"] is True
    assert data["summary"]["recall"] == 0.5  # one slot, two files per change
    assert {"hash", "subject", "files", "found", "baseline_found"} <= set(data["cases"][0])
