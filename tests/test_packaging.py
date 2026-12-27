"""What people find when they look for Tiffin AI: the packages on PyPI and the entry in the MCP Registry."""

import json
import re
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


def test_the_examples_pin_this_version():
    """People copy these lines, and an old version passes files that a newer one says it could not check."""
    pages = [ROOT / "README.md", *sorted((ROOT / "docs").rglob("*.md"))]
    texts = {page.relative_to(ROOT).as_posix(): page.read_text(encoding="utf-8") for page in pages}
    action = {(name, pin) for name, text in texts.items() for pin in re.findall(r"tiffin-ai/tiffinai@([\w.]*\w)", text)}
    package = {(name, pin) for name, text in texts.items() for pin in re.findall(r"tiffin(?:box)?ai==([\w.]*\w)", text)}
    both = ("README.md", "docs/github-action.md")
    assert action == {(name, f"v{__version__}") for name in both}
    assert package == {(name, __version__) for name in both}


@pytest.mark.parametrize("name", ["README.md", "pypi-alias/README.md"])
def test_every_link_works_from_pypi(name):
    """These are the packages' pages on PyPI, where a link to a file of the repository leads nowhere."""
    text = (ROOT / name).read_text(encoding="utf-8")
    links = re.findall(r"\]\(\s*<?([^)\s>]+)", text)
    links += re.findall(r"^ {0,3}\[[^\]]+\]:\s*<?([^\s>]+)", text, re.MULTILINE)
    links += re.findall(r"""\b(?:href|src)=["']([^"']+)""", text)
    assert links
    assert [link for link in links if not re.match(r"#|[a-z][a-z0-9+.-]*:", link)] == []
