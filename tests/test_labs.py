"""The experimental commands live under `tiffinai labs`; the old names still work, hidden, with a note."""

from __future__ import annotations

import re

import pytest
from typer.testing import CliRunner

from tiffinai import __version__
from tiffinai.cli import app

CORE = ["init", "check", "replay", "approve", "build", "export", "import", "map", "rework", "settings", "version"]
MOVED = ["savings", "report", "overhead", "bench", "eval", "dashboard"]


def commands(output: str) -> set[str]:
    """The command names in a help page's Commands box."""
    box = output.split("Commands", 1)[1]
    return set(re.findall(r"^[|│] (\w+)\s", box, re.M))


def test_default_help_shows_only_the_core():
    shown = commands(CliRunner().invoke(app, ["--help"]).output)
    assert shown == set(CORE) | {"labs"}


def test_labs_holds_the_experimental_commands():
    shown = commands(CliRunner().invoke(app, ["labs", "--help"]).output)
    assert shown == set(MOVED)


@pytest.mark.parametrize("name", MOVED)
def test_old_names_still_exist_but_are_hidden(name):
    result = CliRunner().invoke(app, [name, "--help"])
    assert result.exit_code == 0
    assert name not in commands(CliRunner().invoke(app, ["--help"]).output)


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
