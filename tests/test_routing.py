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


# What history predicts is shown, never a measure of size: the README typo once went to Opus because six
# files that often changed with README.md were counted as files to change.
NOISE = ["src/app/models.py", "src/app/views.py", "docs/index.md", "tests/test_views.py", "scripts/release.sh"]


def test_a_typo_stays_small_whatever_the_history():
    plain = assess("Fix a typo in README.md", ["README.md"])
    noisy = assess("Fix a typo in README.md", ["README.md"], predicted=NOISE)
    assert plain.tier == noisy.tier == "trivial"
    assert recommend(noisy).tier == "economy" and recommend(noisy).model == "claude-haiku-5-5"
    assert noisy.predicted == NOISE and noisy.files == ["README.md"]
    assert not any(s.name == "spread" for s in noisy.signals)
    # Files the task itself touches still count: those it names, and those this session already edited.
    assert assess("Fix the crash when saving", ["a/x.py", "b/y.py", "c/z.py"]).tier == "complex"


def test_predicted_protected_paths_count_only_when_the_task_names_nothing():
    guessed = ["app/auth/tokens.py"]
    assert assess("Fix the crash when saving", predicted=guessed).risks == ["protected path (predicted)"]
    assert assess("Fix a typo in README.md", ["README.md"], predicted=guessed).risks == []
    assert assess("Fix a typo in app/auth/views.py", ["app/auth/views.py"]).tier == "critical"  # named: kept


def test_what_not_to_do_is_not_the_task():
    assert assess("Fix the typo in README.md. Do not touch the authentication code.", ["README.md"]).tier == "trivial"
    assert assess("Fix a typo in README.md without touching anything related to deployment", ["README.md"]).risks == []
    assert assess("Split the monolithic models.py into a package without breaking imports").tier == "complex"


def test_several_requests_are_sized_by_the_biggest():
    assert assess("Fix the typo in README.md and add pagination to the users endpoint", ["README.md"]).tier == "standard"
    assert assess("Fix the typo in README.md and refactor the payment module", ["README.md"]).tier == "critical"
    # A documentation file named in one request doesn't make the other one documentation.
    assert assess("Only change README.md, and also update the API handlers to match", ["README.md"]).tier == "standard"


def test_unclear_tasks_keep_the_selection():
    for task in ("Fix it", "Resolve the issue", "Finish the implementation", "Something is wrong with checkout",
                 "Can you look at this?", "It doesn't work"):
        a = assess(task)
        assert a.tier == "unknown" and recommend(a).keeps_selection, task
    assert assess("Fix it", ["src/a.py"]).tier != "unknown"  # an edited file says what "it" is


def test_a_model_the_task_names_is_kept():
    r = recommend(assess("Use Opus to fix the typo in the README"))
    assert r.keeps_selection and "Opus" in " ".join(r.notes)
    assert not assess("Don't use opus, fix the README typo").asked_model


def test_signing_in_written_any_way_is_sensitive():
    for task in ("Fix sign in with Google", "Change the JWT token lifetime", "Change the CSRF settings",
                 "Change the session token expiry for logged-in users"):
        assert assess(task).tier == "critical", task
    assert assess("Fix the session timeout in the UI").tier == "standard"  # still not sign-in work


def test_small_edits_in_other_words_and_languages():
    assert assess("Change the Submit button label to Save").tier == "trivial"
    assert assess("Remove an unused import in api/views.py", ["api/views.py"]).tier == "simple"
    assert assess("Corrige la errata en README.md", ["README.md"]).tier == "simple"  # a documentation file, any language
    assert assess("Add a title field to the posts API").tier == "standard"  # adding a feature is not a text edit
    assert assess("Handle the error when the uploaded file is empty").tier == "standard"


def test_dimensions_are_judged_separately():
    d = assess("Fix a typo in README.md", ["README.md"], predicted=NOISE).dimensions
    assert d["scope"] == "named or edited files" and d["context_files"] == 1 and d["risk"] == "none found"
    assert d["reasoning"] == "low" and d["verification"] == "none"
    hard = assess("Rewrite the authentication architecture documentation for the new distributed authorization design")
    assert hard.tier == "critical" and hard.dimensions["reasoning"] == "high"
    assert assess("keep going").dimensions["ambiguity"] == "high"


def test_routing_evaluation(tmp_path):
    from tiffinai import routing_eval

    cases = tmp_path / "cases.jsonl"
    cases.write_text("\n".join(json.dumps(c) for c in [
        {"id": "a", "class": "trivial", "task": "Fix a typo in README.md", "files": ["README.md"], "predicted": NOISE},
        {"id": "b", "class": "critical", "task": "Modify payment authorization"},
        {"id": "c", "class": "ambiguous", "task": "keep going"},
        {"id": "d", "class": "complex", "task": "Port the build from webpack to vite"},
    ]), encoding="utf-8")
    results = routing_eval.run(routing_eval.load([cases]))
    s = routing_eval.summary(results)
    assert s["cases"] == 4 and s["acceptable_tier"] == 0.75 and s["underclassified"] == 0.25
    assert s["unsafe_downgrades"] == 0 and s["abstained_on_unclear"] == 1.0 and s["premium_for_small_tasks"] == 0.0
    assert s["history_changed_outcome"] == 0.0 and s["confusion"]["trivial"]["trivial"] == 1
    assert "Not acceptable" in routing_eval.render(results) and "webpack" in routing_eval.render(results)
    bad = tmp_path / "bad.jsonl"
    bad.write_text('{"task": "x", "class": "huge"}', encoding="utf-8")
    with pytest.raises(ValueError):
        routing_eval.load([bad])
    out = runner.invoke(app, ["labs", "eval", "routing", "--cases", str(cases), "--json"])
    assert out.exit_code == 0, out.output
    assert json.loads(out.output)["summary"]["cases"] == 4


def test_the_shipped_routing_cases_meet_the_targets():
    """The labelled tasks in benchmarks/routing: no sensitive task routed down, unclear ones abstained on, no
    premium model for small ones. The held-out files were written before tuning; see benchmarks/routing/RESULTS.md."""
    from pathlib import Path

    from tiffinai import routing_eval

    paths = sorted((Path(__file__).parent.parent / "benchmarks" / "routing").glob("*.jsonl"))
    s = routing_eval.summary(routing_eval.run(routing_eval.load(paths)))
    assert s["cases"] >= 200 and s["unsafe_downgrades"] == 0 and s["abstained_on_unclear"] == 1.0
    assert s["premium_for_small_tasks"] < 0.05 and s["acceptable_tier"] >= 0.9 and s["history_changed_outcome"] == 0.0


def test_without_and_dont_that_describe_the_bug_stay_in_it():
    # Reported: both were "standard" with no risk, because every clause after "without" was dropped as if it
    # were an instruction about what not to touch.
    assert assess("Fix the bug that lets users view other accounts without authentication.").risks == ["authentication"]
    assert assess("Fix the bug that lets customers place orders without payment.").risks == ["payments"]
    assert assess("Fix the bug where users don't need to log in to see the admin page").tier == "critical"
    assert assess("Fix the job that deletes user records without confirmation").tier == "critical"
    # Instructions about what not to edit still don't make the work sensitive.
    assert assess("Fix the typo in README.md; do not modify the payment code", ["README.md"]).risks == []
    assert assess("Correct the spelling in docs/faq.md without touching the authentication pages", ["docs/faq.md"]).risks == []
    assert assess("Rename the variable in parse_rows, leave everything else as it is").tier == "trivial"
    assert assess("Fix the export that runs without a progress bar").tier == "standard"


def test_a_secret_in_two_words_is_sensitive():
    assert "secrets" in assess("Never store the API key in plain text: fix the config loader").risks
    assert "secrets" in assess("Rotate the access token used by the importer").risks
    assert assess("Add a key to the list items in the React table").tier != "critical"
