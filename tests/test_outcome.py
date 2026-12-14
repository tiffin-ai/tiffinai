import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tiffinai import outcome
from tiffinai.cli import app
from tiffinai.index import Index
from tiffinai.outcome import (
    CONDITIONS,
    Options,
    RawRun,
    CaseOutcome,
    OutcomeReport,
    RunResult,
    Task,
    change_range,
    changes_since,
    check_resumable,
    claude_command,
    dirty_files,
    load_report,
    make_copy,
    parse_stream,
    pick_tasks,
    prepare,
    run_outcome,
    runs_left,
)
from tiffinai.settings import map_with_prompts

from .conftest import commit, git, write

runner = CliRunner()
T = 1_700_000_000
NO_PRINT_RULE = (
    "---\nid: no-print\ndescription: No print calls in app code\npaths: [\"app/**\"]\n"
    r'enforce: {kind: grep, pattern: "print\\(", message: "Use logging, not print"}'
    "\n---\nUse logging instead of print.\n"
)


def add_context_files(root: Path) -> None:
    """Commit agent instructions (with Tiffin AI hooks, as `init` writes them), then one more change;
    keep a .context/ with an enforced rule in the working tree, as a user would."""
    settings = {
        "hooks": {
            "UserPromptSubmit": [
                {"hooks": [{"type": "command", "command": "tiffinai hook prompt"}, {"type": "command", "command": "echo mine"}]}
            ],
            "PostToolUse": [{"matcher": "Edit", "hooks": [{"type": "command", "command": "tiffinai hook post-edit"}]}],
        }
    }
    commit(root, "Add agent instructions", {
        "CLAUDE.md": "# App\nAlways run the tests.\n",
        ".claude/settings.json": json.dumps(settings),
        ".claude/rules/style.md": "Use four spaces.\n",
    }, T + 5 * 86400)
    commit(root, "Make session expiry configurable", {
        "app/auth/session.py": "def create_session(user):\n    return user\n\ndef session_expired(limit=30):\n    return False\n",
    }, T + 6 * 86400)
    write(root, ".context/core.md", "A small Python app. Run pytest.\n")
    write(root, ".context/no-print.md", NO_PRINT_RULE)


def snapshot(root: Path) -> str:
    status = subprocess.run(["git", "status", "--porcelain"], cwd=root, capture_output=True, text=True).stdout
    refs = subprocess.run(["git", "for-each-ref"], cwd=root, capture_output=True, text=True).stdout
    return status + refs


def git_out(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True).stdout


def fake_agent(fail: str | None = None):
    """Stands in for Claude Code: edits session.py and prints a stream-json transcript.

    Without Tiffin AI it also searches, adds a print() (breaking the enforced rule) and costs twice as much.
    """
    calls = []

    def run(cmd, prompt, cwd, timeout):
        config = json.loads(Path(cmd[cmd.index("--mcp-config") + 1]).read_text(encoding="utf-8"))
        tiffin = "tiffinai" in config["mcpServers"]
        name = "tiffin" if tiffin else "full"
        settings = cwd / ".claude" / "settings.json"
        calls.append({
            "condition": name,
            "prompt": prompt,
            "cwd": cwd,
            "claude_md": (cwd / "CLAUDE.md").exists(),
            "context": (cwd / ".context" / "no-print.md").exists(),
            "hooks": settings.read_text(encoding="utf-8") if settings.exists() else "",
        })
        if fail == name:
            return RawRun(1, "", "boom: not logged in", 0.5)
        target = cwd / "app" / "auth" / "session.py"
        target.write_text(target.read_text() + ("\ndef fixed():\n    pass\n" if tiffin else "\ndef fixed():\n    print('x')\n"))
        usage = {"input_tokens": 100, "cache_creation_input_tokens": 1000, "cache_read_input_tokens": 5000, "output_tokens": 200}
        tools = [{"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": str(target)}}]
        if not tiffin:
            tools.append({"type": "tool_use", "id": "t0", "name": "Grep", "input": {"pattern": "session"}})
        else:
            tools.append({"type": "tool_use", "id": "t0", "name": "mcp__tiffinai__get_context", "input": {"task": prompt}})
        lines = [
            {"type": "system", "subtype": "init", "mcp_servers": [{"name": "tiffinai", "status": "connected"}] if tiffin else []},
            {"type": "assistant", "message": {"id": "m1", "content": tools, "usage": usage}},
            {"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "t1", "content": "def create_session(user): ..." * 10},
                {"type": "tool_result", "tool_use_id": "t0", "content": "app/auth/session.py"},
            ]}},
            {"type": "assistant", "message": {"id": "m2", "content": [
                {"type": "tool_use", "id": "t2", "name": "Edit", "input": {"file_path": str(target)}}
            ], "usage": usage}},
            {"type": "result", "subtype": "success", "is_error": False, "num_turns": 3,
             "total_cost_usd": 0.25 if tiffin else 0.5, "usage": usage},
        ]
        return RawRun(0, "\n".join(json.dumps(line) for line in lines) + "\n", "", 30.0 if tiffin else 60.0)

    run.calls = calls
    return run


def test_pick_tasks_replays_focused_changes_to_existing_files(repo):
    add_context_files(repo.root)
    tasks = pick_tasks(repo, n=10)
    # Left out: the first commit (no parent) and changes that only added files.
    assert [t.subject for t in tasks] == [
        "Make session expiry configurable",
        "Fix session timeout bug in login flow",
        "Fix login redirect after session expiry",
    ]
    assert tasks[0].files == ["app/auth/session.py"] and tasks[0].prompt == "Make session expiry configurable"
    assert len(pick_tasks(repo, n=2)) == 2

    redirect = git_out(repo.root, "log", "--format=%h", "-n1", "--grep", "redirect").strip()
    assert [t.subject for t in pick_tasks(repo, commits=[redirect])] == ["Fix login redirect after session expiry"]
    with pytest.raises(ValueError, match="No commit named"):
        pick_tasks(repo, commits=["nope"])


def test_copy_starts_at_the_parent_and_cannot_see_later_commits(repo, tmp_path):
    git(repo.root, "tag", "v1")
    before = snapshot(repo.root)
    copy = make_copy(repo, "HEAD~2", tmp_path / "copy")

    assert git_out(copy.root, "log", "--all", "--format=%s").splitlines() == [
        "Add invoice totals to billing",
        "Fix login redirect after session expiry",
        "Add login form and session handling",
    ]
    assert git_out(copy.root, "tag").strip() == "" and git_out(copy.root, "remote").strip() == ""
    assert git_out(copy.root, "reflog").strip() == ""
    assert "return True" not in (copy.root / "app/auth/session.py").read_text()  # the timeout fix comes later
    assert not (copy.root / "docs").exists()
    assert snapshot(repo.root) == before  # the user's repo is untouched


def test_conditions_get_what_they_should(repo, tmp_path):
    add_context_files(repo.root)
    task = pick_tasks(repo, n=1)[0]  # its parent has CLAUDE.md and the committed hooks

    full = make_copy(repo, task.hash + "^", tmp_path / "full")
    setup = prepare(full, CONDITIONS["full"], repo.context_dir, task, tmp_path / "full.json", sys.executable)
    assert setup.removed == [] and (full.root / "CLAUDE.md").exists()
    hooks = (full.root / ".claude" / "settings.json").read_text()
    assert "echo mine" in hooks and "tiffinai" not in hooks  # the repo's own Tiffin AI hooks are taken out
    assert json.loads((tmp_path / "full.json").read_text()) == {"mcpServers": {}}

    tiffin = make_copy(repo, task.hash + "^", tmp_path / "tiffin")
    setup = prepare(tiffin, CONDITIONS["tiffin"], repo.context_dir, task, tmp_path / "tiffin.json", sys.executable)
    assert setup.error == ""
    assert sorted(setup.removed) == [".claude/rules/style.md", "CLAUDE.md"]
    assert not (tiffin.root / "CLAUDE.md").exists() and (tiffin.root / ".context" / "no-print.md").exists()
    with Index(tiffin.db_path) as index:
        assert index.commit_count() == 6  # history up to the parent, not the change itself
    hooks = json.loads((tiffin.root / ".claude" / "settings.json").read_text())["hooks"]
    commands = [h["command"] for e in hooks["UserPromptSubmit"] for h in e["hooks"]]
    assert "echo mine" in commands and any(c.endswith("-m tiffinai hook prompt") for c in commands)
    assert hooks["PostToolUse"][0]["hooks"][0]["command"].endswith("-m tiffinai hook post-edit")
    server = json.loads((tmp_path / "tiffin.json").read_text())["mcpServers"]["tiffinai"]
    assert server["args"] == ["-m", "tiffinai", "serve"]
    assert hooks["SubagentStart"][0]["hooks"][0]["command"].endswith("-m tiffinai hook subagent-start")
    assert setup.map_files == [] and setup.context_tokens > 0  # the agent gets what a user would: no map...
    assert not map_with_prompts(tiffin)
    mapped = make_copy(repo, task.hash + "^", tmp_path / "mapped")
    setup = prepare(mapped, CONDITIONS["tiffin"], repo.context_dir, task, tmp_path / "mapped.json", sys.executable, with_map=True)
    assert "app/auth/session.py" in setup.map_files and map_with_prompts(mapped)  # ...unless the eval is about the map
    assert not map_with_prompts(repo)

    # Only what the agent does counts as its change, not the setup.
    before = dirty_files(tiffin.root)
    assert "CLAUDE.md" in before
    (tiffin.root / "app" / "auth" / "session.py").write_text("changed\n")
    write(tiffin.root, "app/auth/tokens.py", "new\n")
    assert changes_since(before, dirty_files(tiffin.root)) == ["app/auth/session.py", "app/auth/tokens.py"]


def test_an_eval_from_before_the_map_was_a_choice_goes_on_with_it(tmp_path):
    saved = outcome.OutcomeReport(conditions=["tiffin"], options={"repeats": 2}, cases=[], results_dir=str(tmp_path))
    assert outcome.options_of(saved).map and not Options().map
    saved.options["map"] = False
    assert not outcome.options_of(saved).map


def test_parse_stream_reads_tool_calls_and_totals(tmp_path):
    root = tmp_path.resolve()
    lines = [
        "not json",
        json.dumps({"type": "system", "subtype": "init", "mcp_servers": [{"name": "tiffinai", "status": "connected"}]}),
        json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Read", "input": {"file_path": str(root / "app" / "a.py")}},
            {"type": "tool_use", "name": "Read", "input": {"file_path": str(root / "app" / "a.py")}},
            {"type": "tool_use", "name": "Grep", "input": {"pattern": "x"}},
        ]}}),
        json.dumps({"type": "result", "subtype": "error_max_turns", "is_error": True, "num_turns": 40,
                    "total_cost_usd": 1.5, "usage": {"input_tokens": 3, "output_tokens": 4}}),
    ]
    stats = parse_stream("\n".join(lines), root)
    assert stats.has_result and stats.subtype == "error_max_turns" and stats.turns == 40
    assert stats.cost_usd == 1.5
    assert stats.usage == {"input_tokens": 3, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 4}
    assert stats.tool_calls == {"Read": 2, "Grep": 1} and stats.files_read == ["app/a.py"]
    assert stats.mcp == {"tiffinai": "connected"}
    told = {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": "Context from Tiffin AI:\n" + "x" * 376}}
    hook = {"type": "system", "subtype": "hook_response", "hook_event": "PostToolUse", "output": json.dumps(told)}
    others = {**hook, "output": "someone else's hook"}
    assert parse_stream("\n".join(json.dumps(m) for m in (hook, others, hook)), root).hook_tokens == 200
    assert not parse_stream("", root).has_result


def test_claude_command_keeps_the_run_contained(tmp_path):
    def value(flag):
        return cmd[cmd.index(flag) + 1]

    cmd = claude_command("claude", tmp_path / "mcp.json", max_turns=12)
    assert cmd[:2] == ["claude", "-p"] and "stream-json" in cmd and "--verbose" in cmd
    assert value("--max-turns") == "12"
    # The user's own settings, plugins and skills stay out; the copy's hooks (project settings) stay in.
    assert value("--setting-sources") == "project"
    assert value("--tools") == "Read,Edit,Write,Glob,Grep"
    assert value("--disallowedTools") == "WebFetch,WebSearch,Bash,PowerShell"  # Windows has both shells
    assert value("--allowedTools") == "mcp__tiffinai"  # nobody is there to approve Tiffin AI's tools
    assert "--model" not in cmd
    assert cmd[-3:] == ["--strict-mcp-config", "--mcp-config", str(tmp_path / "mcp.json")]

    cmd = claude_command("claude", tmp_path / "mcp.json", max_turns=12, model="sonnet", allow_bash=True)
    assert value("--allowedTools") == "mcp__tiffinai,Bash,PowerShell" and value("--tools").endswith("Grep,Bash,PowerShell")
    assert value("--disallowedTools") == "WebFetch,WebSearch"
    assert value("--model") == "sonnet"


def test_run_outcome_compares_conditions(repo, tmp_path):
    add_context_files(repo.root)
    tasks = pick_tasks(repo, n=2)
    check = tmp_path / "check.py"
    check.write_text(
        "import pathlib, sys\nsys.exit(0 if 'def fixed' in pathlib.Path('app/auth/session.py').read_text() else 1)\n"
    )
    before = snapshot(repo.root)
    agent = fake_agent()
    report = run_outcome(
        repo, tasks, Options(test_cmd=f'"{sys.executable}" "{check}"', map=True), runner=agent, out_dir=tmp_path / "out"
    )

    # Every task ran under both conditions, taking turns at going first.
    assert [c["condition"] for c in agent.calls] == ["full", "tiffin", "tiffin", "full"]
    assert [c["prompt"] for c in agent.calls][::2] == [t.subject for t in tasks]
    assert all(not c["context"] and "tiffinai" not in c["hooks"] for c in agent.calls if c["condition"] == "full")
    assert all(c["context"] and "-m tiffinai hook prompt" in c["hooks"] for c in agent.calls if c["condition"] == "tiffin")
    assert not any(c["claude_md"] for c in agent.calls if c["condition"] == "tiffin")
    assert any(c["claude_md"] for c in agent.calls if c["condition"] == "full")

    case = report.cases[0]
    assert list(case.runs) == ["full", "tiffin"]
    full, tiffin = case.runs["full"], case.runs["tiffin"]
    assert full.ok and tiffin.ok
    assert full.edited == full.found == ["app/auth/session.py"]
    assert full.files_read == ["app/auth/session.py"] and full.tests_passed is True
    assert len(full.violations) == 1 and "logging" in full.violations[0]
    assert tiffin.violations == [] and tiffin.removed == [".claude/rules/style.md", "CLAUDE.md"]
    assert "app/auth/session.py" in tiffin.map_files
    assert tiffin.tiffin_calls == 1 and full.searches == 1
    assert tiffin.content_tokens["Read"] > 0
    assert Path(full.transcript).exists() and (tmp_path / "out" / "results.json").exists()

    s_full, s_tiffin = report.summary("full"), report.summary("tiffin")
    assert s_full["tasks"] == 2 and s_full["cost_usd"] == 0.5 and s_tiffin["cost_usd"] == 0.25
    # The second change also edited login.py, which the fake agent never touches: (1 + 1/2) / 2.
    assert s_tiffin["files_found"] == 0.75 and s_full["violations"] == 2 and s_tiffin["tests_passed"] == 2
    text = report.render()
    assert "Outcome eval: 2 past changes" in text and "2 finished in every condition" in text
    assert "full context file" in text and "Tiffin AI" in text and "-50%" in text
    data = json.loads(report.to_json())
    assert data["summary"][1]["condition"] == "tiffin" and data["cases"][0]["runs"]["full"]["cost_usd"] == 0.5

    assert snapshot(repo.root) == before  # nothing changed in the user's repo...
    assert not any(c["cwd"].exists() for c in agent.calls)  # ...and the copies are gone


def test_a_failed_run_is_reported_and_left_out(repo, tmp_path):
    add_context_files(repo.root)
    tasks = pick_tasks(repo, n=1)
    report = run_outcome(repo, tasks, Options(), runner=fake_agent(fail="tiffin"), out_dir=tmp_path / "out")
    run = report.cases[0].runs["tiffin"]
    assert not run.ok and "boom: not logged in" in run.error
    assert report.paired() == [] and report.summary("full")["failed_runs"] == 0
    assert report.summary("tiffin")["failed_runs"] == 1
    assert "Runs that failed (1)" in report.render()

    def crash(*_args):
        raise RuntimeError("disk full")

    report = run_outcome(repo, tasks, Options(conditions=("full",)), runner=crash, out_dir=tmp_path / "out2")
    assert "disk full" in report.cases[0].runs["full"].error


def limited_after(agent, runs: int):
    """``agent``, until Claude's usage limit is reached: the messages Claude Code 2.1 then prints."""
    lines = [
        {"type": "system", "subtype": "init", "mcp_servers": [], "model": "claude-x", "claude_code_version": "2.1.345"},
        {"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": 1797011400, "rateLimitType": "five_hour"}},
        {"type": "result", "subtype": "success", "is_error": True, "api_error_status": 429, "num_turns": 1,
         "total_cost_usd": 0, "usage": {}, "result": "You've hit your 5-hour limit"},
    ]

    def run(cmd, prompt, cwd, timeout):
        if len(agent.calls) >= runs:
            return RawRun(1, "\n".join(json.dumps(line) for line in lines), "", 1.5)
        return agent(cmd, prompt, cwd, timeout)

    return run


def test_repeats_run_every_task_again_and_take_turns_at_going_first(repo, tmp_path):
    add_context_files(repo.root)
    tasks = pick_tasks(repo, n=2)
    agent = fake_agent()
    report = run_outcome(repo, tasks, Options(repeats=2), runner=agent, out_dir=tmp_path / "out")
    assert [c["prompt"] for c in agent.calls][::2] == [t.subject for t in tasks] * 2  # all the tasks, then all again
    assert [c["condition"] for c in agent.calls] == ["full", "tiffin", "tiffin", "full", "tiffin", "full", "full", "tiffin"]
    assert [c.trial for c in report.cases] == [1, 1, 2, 2]
    assert len({c.runs["full"].transcript for c in report.cases}) == 4  # no repeat overwrites another
    summary = report.summary("tiffin")
    assert summary["tasks"] == 2 and summary["runs"] == 4 and summary["cost_usd"] == 0.25
    text = report.render()
    assert "2 times per condition" in text and "4 of 4 repeats, over 2 changes" in text
    assert "Between repeats of the same task, cost typically varied by 0%" in text
    assert "Fewer than 5 tasks" in text  # two tasks can't show how sure a change is


def test_usage_limit_stops_the_eval_and_resume_finishes_it(repo, tmp_path):
    add_context_files(repo.root)
    tasks, out = pick_tasks(repo, n=2), tmp_path / "out"
    agent = fake_agent()
    report = run_outcome(repo, tasks, Options(repeats=2), runner=limited_after(agent, 3), out_dir=out)
    assert len(agent.calls) == 3  # nothing was started after the limit
    assert "usage limit was reached. It resets at" in report.stopped and "STOPPED EARLY" in report.render()
    assert [list(c.runs) for c in report.cases] == [["full", "tiffin"], ["tiffin"]]  # the cut-off run isn't a result
    assert report.summary("full")["failed_runs"] == 0

    saved = load_report(out)
    assert runs_left(saved) == 5
    check_resumable(repo, saved)
    rest = fake_agent()
    done = run_outcome(repo, [], Options(repeats=2), runner=rest, resume=saved)
    assert len(rest.calls) == 5 and not done.stopped and runs_left(done) == 0
    assert len(done.paired()) == 4 and runs_left(load_report(out)) == 0

    write(repo.root, ".context/new-rule.md", "---\nid: new-rule\n---\nA rule the first runs never had.\n")
    with pytest.raises(ValueError, match="has changed since"):
        check_resumable(repo, saved)


def results(costs: dict[str, list[tuple[float, float]]], model: str = "claude-x") -> OutcomeReport:
    """A report with made-up costs: task -> (full, tiffin) for each repeat."""
    cases = [
        CaseOutcome(task, task, task, ["a.py"], trial=n, runs={
            name: RunResult(name, ok=True, cost_usd=cost, usage={"input_tokens": 10}, seconds=1, found=["a.py"], model=model)
            for name, cost in zip(("full", "tiffin"), pair)
        })
        for task, pairs in costs.items() for n, pair in enumerate(pairs, 1)
    ]
    tasks = [Task(t, t, t, ["a.py"]) for t in costs]
    return OutcomeReport(["full", "tiffin"], {"repeats": max(map(len, costs.values()))}, cases, tasks=tasks)


def test_ranges_tell_a_real_change_from_noise():
    cheaper = results({f"t{i}": [(1.0 + i / 10, 0.5 + i / 20)] for i in range(8)}).comparison("tiffin")["cost_usd"]
    assert cheaper["change"] == pytest.approx(-0.5) and cheaper["clear"] and cheaper["high"] < 0

    mixed = results({f"t{i}": [(1.0, 0.5 if i % 2 else 1.4)] for i in range(8)})
    row = mixed.comparison("tiffin")["cost_usd"]
    assert row["low"] < 0 < row["high"] and not row["clear"]
    assert "no clear difference" in mixed.render()
    assert change_range([1, 2, 3], [2, 3, 4]) == change_range([1, 2, 3], [2, 3, 4])  # the same data, the same range

    # A task with more finished repeats doesn't count for more: t0 is 1.0 -> 2.0 however often it ran.
    uneven = results({"t0": [(1.0, 2.0)] * 5, **{f"t{i}": [(1.0, 1.0)] for i in range(1, 5)}})
    assert uneven.summary("tiffin")["cost_usd"] == pytest.approx(1.2)
    assert uneven.comparison("tiffin")["cost_usd"]["change"] == pytest.approx(0.2)


def test_a_model_change_during_the_eval_is_flagged():
    report = results({"t0": [(1.0, 1.0)], "t1": [(1.0, 1.0)]})
    assert "Model: claude-x." in report.render() and "WARNING" not in report.render()
    report.cases[1].runs["tiffin"].model = "claude-y"
    assert "not comparable" in report.render()
    assert [s["model"] for s in json.loads(report.to_json())["setups"]] == ["claude-x", "claude-y"]


def test_cli_resume(repo, tmp_path, monkeypatch):
    monkeypatch.chdir(repo.root)
    add_context_files(repo.root)
    monkeypatch.setattr(outcome, "find_claude", lambda name: name)
    monkeypatch.setattr(outcome, "run_claude", limited_after(fake_agent(), 1))
    r = runner.invoke(app, ["labs", "eval", "outcome", "-n", "2", "--yes"])
    assert r.exit_code == 0 and "STOPPED EARLY" in r.output and "--resume" in r.output
    folder = next((repo.root / ".tiffinai" / "eval").iterdir())

    r = runner.invoke(app, ["labs", "eval", "outcome", "--resume", str(folder), "--dry-run"])
    assert "3 Claude Code runs are left" in r.output
    monkeypatch.setattr(outcome, "run_claude", fake_agent())
    r = runner.invoke(app, ["labs", "eval", "outcome", "--resume", str(folder)], input="y\n")
    assert r.exit_code == 0 and "Start the 3 Claude Code runs" in r.output and "2 finished in every condition" in r.output
    r = runner.invoke(app, ["labs", "eval", "outcome", "--resume", str(folder)])
    assert "already complete" in r.output
    r = runner.invoke(app, ["labs", "eval", "outcome", "--resume", str(tmp_path / "nope")])
    assert r.exit_code == 1 and "No results.json" in r.output


def test_a_run_that_was_refused_tiffin_ais_tools_does_not_count(repo, tmp_path):
    add_context_files(repo.root)
    agent = fake_agent()

    def refusing(tool):
        def run(*args):
            raw = agent(*args)
            *lines, last = raw.stdout.strip().splitlines()
            raw.stdout = "\n".join([*lines, json.dumps({**json.loads(last), "permission_denials": [{"tool_name": tool}]})])
            return raw
        return run

    tasks, opts = pick_tasks(repo, n=1), Options(conditions=("tiffin",))
    run = run_outcome(repo, tasks, opts, refusing("mcp__tiffinai__check"), tmp_path / "a").cases[0].runs["tiffin"]
    assert not run.ok and "refused Tiffin AI's own tools: mcp__tiffinai__check" in run.error
    run = run_outcome(repo, tasks, opts, refusing("Bash"), tmp_path / "b").cases[0].runs["tiffin"]
    assert run.ok  # shells are refused on purpose, in every condition
    assert run_outcome(repo, tasks, opts, refusing("Read"), tmp_path / "c").cases[0].runs["tiffin"].ok  # it recovered


def test_an_agent_that_never_found_its_files_does_not_count(repo, tmp_path):
    add_context_files(repo.root)
    result = {"type": "result", "subtype": "success", "num_turns": 4, "usage": {}, "permission_denials": [{"tool_name": "Read"}]}
    cwds = []

    def lost(_cmd, _prompt, cwd, _timeout):
        cwds.append(cwd)
        return RawRun(0, json.dumps(result), "", 1.0)

    run = run_outcome(repo, pick_tasks(repo, n=1), Options(conditions=("full",)), lost, tmp_path / "out").cases[0].runs["full"]
    assert not run.ok and "refused its files" in run.error
    assert re.fullmatch(r"tiffinai-eval-[0-9a-f]{8}", cwds[0].parent.name)  # a name an agent can copy correctly


def test_cli_eval_outcome(repo, monkeypatch):
    monkeypatch.chdir(repo.root)

    def never(*_args):
        raise AssertionError("no agent should run")

    monkeypatch.setattr(outcome, "run_claude", never)
    r = runner.invoke(app, ["labs", "eval", "outcome", "--dry-run"])
    assert r.exit_code == 1 and "No .context/ here" in r.output

    add_context_files(repo.root)
    r = runner.invoke(app, ["labs", "eval", "outcome", "-c", "bogus"])
    assert r.exit_code == 1 and "Unknown condition(s): bogus" in r.output

    r = runner.invoke(app, ["labs", "eval", "outcome", "--dry-run", "-n", "2"])
    assert r.exit_code == 0, r.output
    assert "Tasks (2)" in r.output and "Make session expiry configurable" in r.output
    assert "full (C1, full context file)" in r.output and "tiffin (C4, Tiffin AI)" in r.output
    assert "your current .context/ (1 rules)" in r.output
    assert "Dry run: 4 Claude Code runs would start" in r.output

    monkeypatch.setattr(outcome, "find_claude", lambda _name: None)
    r = runner.invoke(app, ["labs", "eval", "outcome", "-n", "1"])
    assert r.exit_code == 1 and "was not found" in r.output

    monkeypatch.setattr(outcome, "find_claude", lambda name: name)
    r = runner.invoke(app, ["labs", "eval", "outcome", "-n", "1"], input="n\n")
    assert r.exit_code == 1 and "Start 2 Claude Code runs" in r.output  # declined: nothing ran

    monkeypatch.setattr(outcome, "run_claude", fake_agent())
    r = runner.invoke(app, ["labs", "eval", "outcome", "-n", "1", "--yes"])
    assert r.exit_code == 0, r.output
    assert "Outcome eval: 1 past changes" in r.output and "-50%" in r.output

    r = runner.invoke(app, ["labs", "eval", "outcome", "-n", "1", "--yes", "--json", "-c", "full"])
    assert r.exit_code == 0, r.output
    data = json.loads(r.stdout)
    assert data["conditions"] == ["full"] and data["cases"][0]["runs"]["full"]["ok"] is True


import pytest as _pytest  # noqa: E402

pytestmark = _pytest.mark.slow  # starts programs or runs whole evals: skipped by `pytest -m "not slow"`
