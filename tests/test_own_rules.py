"""The rules this repository keeps for itself: that they arrive where they are needed, and are up to date."""

import re
from pathlib import Path

from tiffinai.changes import whole_file
from tiffinai.checks import check
from tiffinai.chunk import load_chunks
from tiffinai.project import Project
from tiffinai.route import rules_for_file

HERE = Project(Path(__file__).resolve().parents[1])
RULES, ERRORS = load_chunks(HERE.context_dir, HERE.root)
BY_ID = {c.id: c for c in RULES}


def test_the_rule_about_tests_goes_to_everyone():
    assert not ERRORS
    rule = BY_ID["every-behaviour-needs-test"]
    assert rule.scope == "global" and rule.paths == []  # it names conftest.py, and is about every change


def test_the_rule_about_measuring_comes_with_the_code_that_sends():
    def comes_with(file):
        return "measure-what-agents-are-sent" in [c.id for c in rules_for_file(RULES, file)]

    assert all(comes_with(f"src/tiffinai/{name}.py") for name in ("hooks", "mcp_server", "route", "session"))
    assert not any(comes_with(f) for f in ("benchmarks/context_overhead.py", "src/tiffinai/install.py", "src/tiffinai/cli.py"))


def test_the_module_maps_name_every_module():
    modules = {p.name for p in (HERE.root / "src/tiffinai").glob("*.py") if not p.name.startswith("__")}
    for text in (BY_ID["module-map"].body, *((HERE.root / name).read_text(encoding="utf-8") for name in ("CLAUDE.md", "AGENTS.md"))):
        named = set(re.findall(r"`(\w+\.py)`", text))
        assert modules - named == set() and {n for n in named if not (HERE.root / "src/tiffinai" / n).exists()} == set()
    assert BY_ID["module-map"].tokens <= 400  # `build` warns above this


def test_no_line_of_the_hooks_raises():
    """All of the file, not only new lines. Setting the hooks up may fail, so that is another module."""
    rule = BY_ID["hooks-never-raise"]
    assert rule.paths == ["src/tiffinai/hooks.py"] and not rule.trial
    result = check(HERE, [rule], [whole_file(HERE, "src/tiffinai/hooks.py")], lambda _rule: False)
    assert result.applied == [rule] and result.violations == []
    assert re.compile(rule.enforce["pattern"]).search("        raise RuntimeError(path) from exc")  # and it still finds one
