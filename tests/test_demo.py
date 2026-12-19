"""`tiffinai demo`: the real checker on a throwaway project, which is removed afterwards and touches nothing else."""

import tempfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tiffinai import demo
from tiffinai.cli import app


def _demo_folders() -> set[str]:
    return {p.name for p in Path(tempfile.gettempdir()).glob("tiffinai-demo-*")}


def test_demo_shows_real_findings_and_cleans_up(repo, monkeypatch, own_home):
    monkeypatch.chdir(repo.root)
    monkeypatch.setenv("NO_COLOR", "1")
    status = git_status(repo.root)
    home_before = sorted(own_home.rglob("*"))
    before = _demo_folders()
    result = CliRunner().invoke(app, ["demo"])
    assert result.exit_code == 0, result.output
    out = result.output
    assert "app/billing/refunds.py:5: [use-clock] Use clock.now() from app/clock.py." in out
    assert "Why: Tests freeze the clock" in out
    assert "app/models/user.py:3: [model-needs-migration]" in out
    assert out.count("No new problems.") == 2
    assert "invoices.py:5 still calls datetime.now(), and is not flagged" in out
    assert "No agent or model is used" in out
    assert "tiffinai rule add" in out
    assert "\x1b[" not in out  # NO_COLOR, and not a terminal
    assert _demo_folders() == before  # removed
    assert git_status(repo.root) == status  # the folder it ran in is untouched
    assert sorted(own_home.rglob("*")) == home_before  # no settings or approvals written


@pytest.mark.slow
def test_demo_keep_leaves_the_project(monkeypatch, tmp_path):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    result = CliRunner().invoke(app, ["demo", "--keep"])
    assert result.exit_code == 0, result.output
    kept = list(tmp_path.glob("tiffinai-demo-*"))
    assert len(kept) == 1 and (kept[0] / "shop" / ".context" / "rules" / "use-clock.md").is_file()
    assert str(kept[0]) in result.output


def test_demo_without_git_says_so_and_cleans_up(monkeypatch, tmp_path):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    def no_git(*_args, **_kwargs):
        raise OSError("not found")

    monkeypatch.setattr(demo.subprocess, "run", no_git)
    result = CliRunner().invoke(app, ["demo"])
    assert result.exit_code == 2
    assert "The demo needs Git" in result.output
    assert not list(tmp_path.glob("tiffinai-demo-*"))


@pytest.mark.slow
def test_demo_ignores_your_git_settings(monkeypatch, tmp_path):
    """A signing key or a commit hook of yours must not run on the demo's folder."""
    config = tmp_path / "gitconfig"
    config.write_text("[commit]\n\tgpgsign = true\n[gpg]\n\tprogram = no-such-gpg\n[core]\n\thooksPath = /no/such\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    result = CliRunner().invoke(app, ["demo"])
    assert result.exit_code == 0, result.output


def git_status(root: Path) -> dict:
    """Every file in the folder, .git included, with its contents."""
    return {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
