"""The plugin with only skills, in extensions/claude-code-skills/. Anthropic's plugin directory takes hooks and local
servers only from Verified organizations, so this one has neither: it teaches Claude the `tiffinai` command."""

import json
import re
from pathlib import Path

import pytest
import yaml
from typer.main import get_command

from tiffinai.cli import app

PLUGIN = Path(__file__).parent.parent / "extensions" / "claude-code-skills"
SKILLS = {path.parent.name: path.read_text(encoding="utf-8") for path in sorted((PLUGIN / "skills").glob("*/SKILL.md"))}
README = (PLUGIN / "README.md").read_text(encoding="utf-8")


def test_the_plugin_has_only_skills():
    top = {path.name for path in PLUGIN.iterdir()}
    assert top == {".claude-plugin", "skills", "README.md"}
    manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert not {"hooks", "mcpServers", "lspServers"} & manifest.keys() and (PLUGIN / manifest["icon"]).is_file()
    assert set(SKILLS) == {"setup", "draft-checks", "check"} == set(re.findall(r"`/tiffinai:([\w-]+)`", README))


@pytest.mark.parametrize("name", SKILLS)
def test_each_skill_says_when_to_use_it_and_asks_for_no_permissions(name):
    _, head, body = SKILLS[name].split("---\n", 2)
    about = yaml.safe_load(head)
    assert about["name"] == name and "Use " in about["description"] and len(about["description"]) < 300  # in every session
    assert about.keys() == {"name", "description"}  # no hooks, and no tools allowed beforehand
    assert "!`" not in body  # Claude Code runs such a line by itself
    assert set(re.findall(r"`([\w-]+)` skill", body)) <= SKILLS.keys()


@pytest.mark.parametrize("name", [*SKILLS, "README"])
def test_the_commands_it_names_exist(name):
    lines = re.findall(r"`tiffinai ([^`]+)`", SKILLS.get(name, README))
    assert lines
    for line in lines:
        command = get_command(app)
        for word in line.split():
            if word.startswith("--"):
                options = {option for p in command.params for option in (*p.opts, *p.secondary_opts)} | {"--help"}
                assert word in options, line
            elif getattr(command, "commands", None):
                assert word in command.commands, line
                command = command.commands[word]


def test_what_only_the_person_may_do_is_left_to_them():
    assert "Don't install it for them" in SKILLS["setup"] and "wait for the answer" in SKILLS["setup"]
    assert "wait for the answer" in SKILLS["draft-checks"]
    assert "this is not a pass" in SKILLS["check"] and "Don't run it for them" in SKILLS["check"]  # `tiffinai approve`
