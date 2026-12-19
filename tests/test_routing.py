"""Task complexity and model routing: worked out locally, within the user's limits, and never applied by a hook."""

import io
import json

import pytest
from typer.testing import CliRunner

from tiffinai import providers, routing
from tiffinai.cli import app
from tiffinai.complexity import assess
from tiffinai.hooks import prompt_hook
from tiffinai.routing import Limits, read_limits, recommend, set_limit

from .conftest import write

runner = CliRunner()


@pytest.mark.parametrize("task, tier", [
    ("Fix README typo", "trivial"),
    ("Update the docs for the export command", "simple"),
    ("Add a test for the cart total", "simple"),
    ("Add pagination to the users endpoint", "standard"),
    ("Add a CRUD endpoint for tags", "standard"),
    ("Refactor the checkout and order modules to share totals", "complex"),
    ("Investigate the race condition in the job queue", "complex"),
    ("Modify payment authorization", "critical"),
    ("Investigate an unclear production issue", "critical"),
    ("keep going", "unknown"),
])
def test_the_specs_examples(task, tier):
    assert assess(task).tier == tier


def test_short_is_not_small_and_narrow_words_need_company():
    assert assess("fix authentication").tier == "critical"  # three words, and sensitive
    assert assess("Delete inactive users from the database").risks == ["deleting data"]
    assert assess("Fix the session timeout in the UI").tier == "standard"  # "session" alone is not sign-in work
    assert "authentication" in assess("Rotate the session password").risks


def test_files_change_the_answer():
    assert assess("Rename a variable", ["app/auth/tokens.py"]).risks == ["protected path"]
    spread = assess("Fix the crash when saving", ["a/x.py", "b/y.py", "c/z.py", "d/w.py"])
    assert spread.tier == "complex" and any(s.name == "spread" for s in spread.signals)
    assert assess("Fix the crash when saving", [], attempts_failed=1).tier == "complex"


def test_certainty_is_a_heuristic_label():
    assert assess("Modify payment authorization").certainty == "high"  # two risks agree
    assert assess("Make the thing nicer").certainty == "low"  # nothing says how big it is
    assert {assess(t).certainty for t in ("Fix README typo", "keep going")} <= {"low", "medium", "high"}


def test_routing_keeps_the_users_choice_where_it_should():
    standard = recommend(assess("Add pagination to the users endpoint"))
    assert (standard.tier, standard.model, standard.effort_value) == ("standard", "claude-sonnet-5-5", "medium")
    critical = recommend(assess("Modify payment authorization"), selected_model="claude-opus-5-5")
    assert critical.keeps_selection and critical.model is None and critical.selected_model == "claude-opus-5-5"
    assert recommend(assess("keep going")).keeps_selection
    locked = recommend(assess("Fix README typo"), limits=Limits(mode="locked"))
    assert locked.keeps_selection and "locked" in " ".join(locked.notes)


def test_the_ceiling_is_never_exceeded():
    hard = assess("Investigate the race condition in the job queue")
    assert recommend(hard).tier == "advanced"
    capped = recommend(hard, limits=Limits(max_model="standard", max_effort="medium"))
    assert (capped.tier, capped.effort, capped.capped) == ("standard", "medium", True)
    assert capped.model == "claude-sonnet-5-5"


def test_an_agent_tiffin_ai_cant_steer_gets_advice_only():
    r = recommend(assess("Add pagination to the users endpoint"), agent="some-agent")
    assert r.tier == "standard" and r.model is None and r.effort_value is None
    assert any("advice only" in n for n in r.notes)
    assert routing.effort_for(routing.AGENTS["claude"], "minimal") == "low"  # nearest it documents


def test_only_you_set_your_limits(repo, own_home):
    write(repo.root, ".context/settings.json", json.dumps({"routing": {
        "mode": "automatic", "max_model": "maximum", "max_effort": "max", "protected_paths": ["**/vault/**"]}}))
    set_limit("max_model", "standard")
    limits = read_limits(project=repo)
    assert limits.mode == "off" and limits.max_model == "standard" and limits.max_effort == "max"  # the repo set none of it
    assert "**/vault/**" in limits.protected and "**/auth/**" in limits.protected  # but it may protect more
    with pytest.raises(ValueError):
        set_limit("max_model", "gpt-9")
    with pytest.raises(ValueError):
        set_limit("budget", "100")


def test_route_command(repo, monkeypatch):
    monkeypatch.chdir(repo.root)
    done = runner.invoke(app, ["labs", "route", "Modify payment authorization", "--json", "--no-map"])
    data = json.loads(done.output)
    assert data["complexity"]["tier"] == "critical" and data["recommended"]["keeps_selection"] is True
    text = runner.invoke(app, ["labs", "route", "Fix README typo"]).output
    assert "claude-haiku-5-5" in text and "nothing was changed" in text


def test_providers_says_how_strong_each_claim_is():
    found = providers.detect(which=lambda c: "/usr/bin/claude" if c == "claude" else None, version=lambda p: "2.1.345 (Claude Code)")
    claude = next(f for f in found if f.name == "claude")
    assert claude.path and claude.version.startswith("2.1.345") and claude.billing == "unknown"
    assert {c.strength for c in claude.capabilities} <= {providers.VERIFIED, providers.DOCUMENTED, providers.UNKNOWN}
    assert "not installed here" in providers.to_text(providers.detect(which=lambda c: None))


def prompt(repo, text="Modify the payment authorization flow"):
    out = io.StringIO()
    assert prompt_hook(io.StringIO(json.dumps({"prompt": text, "cwd": str(repo.root), "session_id": "s"})), out) == 0
    return json.loads(out.getvalue()) if out.getvalue() else {}


def test_the_hook_records_and_advises_only_when_asked(repo, monkeypatch):
    monkeypatch.chdir(repo.root)
    assert runner.invoke(app, ["init"]).exit_code == 0
    assert "systemMessage" not in prompt(repo)
    assert not (repo.cache_dir / routing.RECORDS).exists()  # off: nothing worked out, nothing kept
    set_limit("mode", "shadow")
    assert "systemMessage" not in prompt(repo)
    assert routing.report(repo)["prompts"] == 1
    set_limit("mode", "advisory")
    advice = prompt(repo, "Add pagination to the users endpoint").get("systemMessage", "")
    assert "standard task" in advice and "Nothing was changed" in advice
    data = routing.report(repo)
    assert data["prompts"] == 2 and data["tiers"] == {"critical": 1, "standard": 1}
    stored = (repo.cache_dir / routing.RECORDS).read_bytes()
    assert b"pagination" not in stored and b"payment" not in stored.replace(b"payments", b"")  # no prompt text
    assert runner.invoke(app, ["labs", "routing", "reset"]).exit_code == 0
    assert routing.report(repo)["prompts"] == 0
