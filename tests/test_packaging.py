"""What people find when they look for Tiffin AI: the packages on PyPI and the entry in the MCP Registry."""

import json
import sys
from importlib.metadata import entry_points
from pathlib import Path

import pytest

from tiffinai import __version__
from tiffinai.cli import app
from tiffinai.main import main

ROOT = Path(__file__).parent.parent
SERVER = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", ["tiffinai", "tiffinboxai"])
def test_both_names_run_the_command_line(name, monkeypatch, capsys):
    """`uvx tiffinboxai` runs the command named like the package, and people type the name they installed."""
    (script,) = {point.value: point for point in entry_points(group="console_scripts", name=name)}.values()
    assert script.load() is main
    monkeypatch.setattr(sys, "argv", [name, "--version"])
    with pytest.raises(SystemExit) as stopped:
        script.load()()
    assert not stopped.value.code
    assert capsys.readouterr().out.strip() == f"tiffinai {__version__}"


def test_the_registry_entry_is_about_this_version():
    (package,) = SERVER["packages"]
    assert SERVER["version"] == package["version"] == __version__
    assert package["identifier"] == "tiffinboxai"


def test_the_registry_entry_starts_the_mcp_server():
    (package,) = SERVER["packages"]
    arguments = [argument["value"] for argument in package["packageArguments"]]
    assert arguments == ["serve"]
    assert arguments[0] in {command.name or command.callback.__name__ for command in app.registered_commands}


def test_the_registry_can_see_that_the_package_is_ours():
    """It looks for this line in the package's page on PyPI, which is the README."""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert f"<!-- mcp-name: {SERVER['name']} -->" in readme
    assert len(SERVER["description"]) <= 100  # the registry refuses a longer one
