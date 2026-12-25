"""The experimental commands live under `tiffinai labs`; the old names still work, hidden, with a note."""

from __future__ import annotations

import pytest
import typer.main
from typer.testing import CliRunner

from tiffinai import __version__
from tiffinai.cli import app

CORE = ["init", "doctor", "check", "replay", "mine", "approve", "build", "export", "import", "map", "rework", "settings", "version", "demo", "rule", "suggest", "uninstall"]
MOVED = ["savings", "report", "overhead", "bench", "eval", "dashboard"]
LABS_ONLY = ["profile", "route", "providers", "routing", "launch", "session", "engine"]  # new since the move: no old name to keep


def shown(group) -> set[str]:
    """The names of the commands a group lists in its help (hidden ones are left out)."""
    return {name for name, command in group.commands.items() if not command.hidden}


def test_default_help_shows_only_the_core():
    assert shown(typer.main.get_command(app)) == set(CORE) | {"labs"}


def test_labs_holds_the_experimental_commands():
    assert shown(typer.main.get_command(app).commands["labs"]) == set(MOVED) | set(LABS_ONLY)


@pytest.mark.parametrize("name", MOVED)
def test_old_names_still_exist_but_are_hidden(name):
    result = CliRunner().invoke(app, [name, "--help"])
    assert result.exit_code == 0
    assert name in typer.main.get_command(app).commands and name not in shown(typer.main.get_command(app))


def test_old_name_prints_one_line_note_to_stderr(repo, monkeypatch):
    monkeypatch.chdir(repo.root)
    old = CliRunner().invoke(app, ["overhead", "--json"])
    new = CliRunner().invoke(app, ["labs", "overhead", "--json"])
    note = "`tiffinai overhead` is now `tiffinai labs overhead`"
    assert note in old.stderr
    assert note not in new.stderr
    assert old.stdout == new.stdout


def test_old_group_name_prints_the_note():
    result = CliRunner().invoke(app, ["eval", "map", "--help"])
    assert result.exit_code == 0
    assert "`tiffinai eval` is now `tiffinai labs eval`" in result.stderr
    assert "now `tiffinai labs eval`" not in CliRunner().invoke(app, ["labs", "eval", "map", "--help"]).stderr


def test_version_flag_matches_version_command():
    flag = CliRunner().invoke(app, ["--version"])
    assert flag.exit_code == 0
    assert flag.stdout == CliRunner().invoke(app, ["version"]).stdout == f"tiffinai {__version__}\n"
