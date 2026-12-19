import json
import os
import subprocess
import sys

import pytest

from tiffinai import perf, profiling
from tiffinai.compile import SEEN_NOTICES
from tiffinai.index import Index
from tiffinai.rework import DB

from .conftest import write
from .test_hooks_cli import fill_core, run

SECRET = "rotate the vendor-api-key in billing"


def setup(repo, monkeypatch):
    run(repo, monkeypatch, "init")
    fill_core(repo)
    write(repo.root, ".context/rules/auth.md", "---\nid: auth-style\npaths: [app/auth/**]\n---\nKeep auth helpers pure.\n")
    write(repo.root, ".context/rules/todo.md", "---\nid: no-todo\npaths: [app/**]\nenforce: {kind: grep, pattern: 'TODO'}\n---\nNo TODOs.\n")
    run(repo, monkeypatch, "build")


def test_profiling_is_off_unless_asked(repo, tmp_path):
    assert profiling.step("x") is profiling.step("y")  # one shared object that does nothing
    target = tmp_path / "profile.jsonl"
    env = {k: v for k, v in os.environ.items() if k != "TIFFINAI_PROFILE"}
    subprocess.run([sys.executable, "-m", "tiffinai", "hook", "prompt"], input="{}", text=True, env=env, capture_output=True, cwd=repo.root)
    assert not target.exists()
    subprocess.run([sys.executable, "-m", "tiffinai", "hook", "prompt"], input="{}", text=True, env={**env, "TIFFINAI_PROFILE": str(target)}, capture_output=True, cwd=repo.root)
    record = json.loads(target.read_text().splitlines()[-1])
    assert record["seconds"] > 0 and "import" in record["steps"]


@pytest.mark.slow
def test_a_profile_says_where_the_time_goes_and_nothing_else(repo, monkeypatch):
    setup(repo, monkeypatch)
    with Index(repo.db_path) as index:
        index.set_meta(SEEN_NOTICES, '["a notice already said"]')
        index.db.commit()
    result = perf.profile_hooks(repo, runs=1, prompt=SECRET, rel="app/auth/login.py")
    data = result.to_json()
    assert {name: h["wall"]["runs"] for name, h in data["hooks"].items()} == {"prompt": 1, "read": 1, "edit": 1, "stop": 1}
    assert data["hooks"]["prompt"]["tokens"] > 0  # core.md went out
    assert data["hooks"]["read"]["tokens"] > 0  # and the auth rule, on reading the file
    assert data["hooks"]["edit"]["counts"]["git"] >= 1
    assert any(k.startswith("sqlite ") for k in data["hooks"]["prompt"]["counts"])
    text = perf.to_text(result) + json.dumps(data)
    for private in (SECRET, "login.py", "auth-style", "Keep auth helpers"):
        assert private not in text
    # It leaves nothing: no sessions, no counted edits, and the notices said as before.
    assert not list((repo.cache_dir / "sessions").glob(perf.PREFIX + "*"))
    assert not (repo.cache_dir / DB).exists()
    with Index(repo.db_path) as index:
        assert index.get_meta(SEEN_NOTICES) == '["a notice already said"]'


def test_startup_lists_what_the_hooks_load(repo, monkeypatch):
    done = run(repo, monkeypatch, "labs", "profile", "startup", "--json", "--top", "50")
    data = json.loads(done.output)
    assert data["hooks_import_us"] > 0
    names = {m["module"] for m in data["modules"]}
    assert "tiffinai.hooks" in names and "tiffinai.cli" not in names and "typer" not in names


def test_summary_needs_100_runs_for_p99():
    assert "p99" not in perf.summary([0.001] * 99)
    s = perf.summary([i / 1000 for i in range(1, 101)])
    assert s["p99"] == pytest.approx(99.0) and s["median"] == pytest.approx(50.5) and s["min"] == 1.0
