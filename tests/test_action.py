"""The GitHub Action: what it runs for each event, and that nothing from outside can get into its script."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parent.parent
ACTION = yaml.safe_load((ROOT / "action.yml").read_text(encoding="utf-8"))
STEP = ACTION["runs"]["steps"][-1]


def bash() -> str:
    found = shutil.which("bash")
    if os.name == "nt":  # the bash of Windows itself starts another system
        near = (folder / "bin" / "bash.exe" for folder in Path(shutil.which("git") or "").resolve().parents)
        found = next((str(path) for path in near if path.exists()), None)
    return found or pytest.skip("no bash here")


def run_action(tmp_path: Path, **env: str) -> tuple[int, list[str], str]:
    """Run the action's script with a stand-in for uv that writes down how it was called."""
    tools = tmp_path / "bin"
    tools.mkdir(exist_ok=True)
    (tools / "uv").write_text('#!/bin/sh\nprintf "%s\\n" "$@" > called.txt\n', encoding="utf-8", newline="\n")
    (tools / "uv").chmod(0o755)
    script = tmp_path / "step.sh"
    script.write_text(f'export PATH="$PWD/bin:$PATH"\n{STEP["run"]}', encoding="utf-8", newline="\n")
    nothing = dict.fromkeys(STEP["env"], "")
    full = {**os.environ, **nothing, "TRIAL": "false", "ALLOW_COMMANDS": "false", "GITHUB_ACTION_PATH": "the action", **env}
    (tmp_path / "called.txt").unlink(missing_ok=True)
    done = subprocess.run([bash(), script.name], cwd=tmp_path, env=full, capture_output=True, text=True)
    called = (tmp_path / "called.txt").read_text(encoding="utf-8").splitlines() if (tmp_path / "called.txt").exists() else []
    return done.returncode, called, done.stdout + done.stderr


def test_a_pull_request_gets_the_rules_of_its_base(tmp_path):
    code, called, _ = run_action(tmp_path, PULL_REQUEST_BASE="abc123", PUSHED_ON_TOP_OF="")
    assert code == 0
    assert called[:3] == ["run", "--project", "the action"] and "--locked" in called
    assert called[called.index("tiffinai") + 1 :] == ["check", "--format", "github", "--base=abc123", "--rules-from=base"]


def test_other_events_and_settings(tmp_path):
    assert run_action(tmp_path, PUSHED_ON_TOP_OF="0" * 40)[1][-1:] == ["--rules-from=here"]  # a new branch
    called = run_action(tmp_path, PULL_REQUEST_BASE="abc", BASE="release", RULES_FROM="main", TRIAL="true", ALLOW_COMMANDS="true")[1]
    assert called[-4:] == ["--trial", "--allow-commands", "--base=release", "--rules-from=main"]
    code, called, said = run_action(tmp_path, TRIAL="yes")
    assert code == 2 and not called and "trial must be true or false" in said


def test_fail_if_empty_defaults_to_unchecked_and_is_passed_on(tmp_path):
    """A README edit in a project whose rules are about its code shouldn't fail the run; rules that can't run should."""
    assert ACTION["inputs"]["fail-if-empty"]["default"] == "unchecked"
    called = run_action(tmp_path, FAIL_IF_EMPTY="unchecked")[1]
    assert "--fail-if-unchecked" in called and "--fail-if-empty" not in called
    code, called, said = run_action(tmp_path, TRIAL="unchecked")
    assert code == 2 and not called and "trial must be true or false" in said  # only fail-if-empty takes it
    assert "--fail-if-empty" in run_action(tmp_path, FAIL_IF_EMPTY="true")[1]
    assert "--fail-if-empty" not in run_action(tmp_path, FAIL_IF_EMPTY="false")[1]
    code, called, said = run_action(tmp_path, FAIL_IF_EMPTY="maybe")
    assert code == 2 and not called and "fail-if-empty must be true or false" in said


def test_settings_are_never_run(tmp_path):
    evil = '"; touch pwned; $(touch pwned) `touch pwned`'
    _, called, _ = run_action(tmp_path, BASE=evil, RULES_FROM=evil)
    assert f"--base={evil}" in called and not (tmp_path / "pwned").exists()
    assert "${{" not in STEP["run"]


def test_outside_actions_are_pinned_to_one_commit():
    workflow = yaml.safe_load((ROOT / ".github/workflows/standards.yml").read_text(encoding="utf-8"))
    steps = ACTION["runs"]["steps"] + workflow["jobs"]["rules"]["steps"]
    outside = [s["uses"] for s in steps if s.get("uses", "./") != "./"]
    assert outside and all(re.fullmatch(r"[\w-]+/[\w-]+@[0-9a-f]{40}", u) for u in outside)
    assert workflow["permissions"] == {"contents": "read"}
    assert "pull_request_target" not in workflow[True]  # YAML reads the key `on` as true


def test_tiffins_own_rules_work():
    """The example in this repository has to be a good one."""
    from tiffinai.checks import rule_problems
    from tiffinai.chunk import load_chunks

    chunks, errors = load_chunks(ROOT / ".context", ROOT)
    rules = {c.id: c for c in chunks if c.enforced}
    assert errors == [] and {"text-encoding", "hooks-never-raise", "new-dependency", "lockfile-in-step"} <= set(rules)
    assert all(rule_problems(c) == [] and c.why and c.paths for c in rules.values())
    assert rules["new-dependency"].trial and rules["lockfile-in-step"].command == "uv lock --check"


def test_the_readme_says_what_a_pull_request_can_still_change():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    paragraph = next(p for p in readme.split("\n\n") if "branch the pull request goes to" in p)
    assert "can still change the workflow file" in paragraph
