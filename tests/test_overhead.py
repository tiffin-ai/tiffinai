"""What Tiffin AI says it costs itself: from a transcript worked out by hand, and from the project's rules."""

import json

from typer.testing import CliRunner

from tiffinai.cli import app
from tiffinai.compile import build_rules
from tiffinai.overhead import expected, render
from tiffinai.report import ClaudeFolder, SessionReport, analyse, analyse_all, claude_project_dir
from tiffinai.settings import set_map_with_prompts

from .conftest import write
from .test_mcp_server import Client
from .test_report import prompt, result, turn, write_jsonl

runner = CliRunner()
RULES = "Context from Tiffin AI:\n\n" + "r" * 375  # 400 characters, so 100 tokens
MAP = "Context from Tiffin AI:\n\nFiles most likely to matter for this task (from git history and code search):\n- `a.py`"


def hooked(text, event="UserPromptSubmit", kind="hook_additional_context", **more):
    content = {"blockingError": {"blockingError": text, "command": "tiffinai hook post-edit"}} if kind == "hook_blocking_error" else {"content": [text]}
    return {"type": "attachment", "timestamp": "2026-03-01T09:30:00Z", "attachment": {"type": kind, "hookEvent": event, **content, **more}}


def lines():
    return [
        {"type": "attachment", "timestamp": "2026-03-01T09:00:00Z", "attachment": {"type": "mcp_instructions_delta", "addedNames": ["other", "tiffinai"], "addedBlocks": ["x" * 4000, "i" * 40]}},
        {"type": "attachment", "timestamp": "2026-03-01T09:00:00Z", "attachment": {"type": "deferred_tools_delta", "addedLines": ["mcp__other__tool", "mcp__tiffinai__check"]}},
        prompt("fix it"), hooked(RULES), hooked("another tool's hook says something"),
        turn("m1", 1000, ("t1", "Edit", {})),  # reads 115 tokens for the first time
        turn("m1", 1000, text="a streamed part of the same turn"),
        result("t1"), hooked("Tiffin AI found rule violations in your last edit. Fix" + "." * 26, "PostToolUse", "hook_blocking_error"),  # 20
        turn("m2", 1000, ("t2", "mcp__tiffinai__search", {})),  # reads the 115 again, and the 20 for the first time
        result("t2", "a" * 80),  # 20
        turn("m3", 1000),  # the 135 again
        {"type": "system", "subtype": "compact_boundary", "timestamp": "2026-03-01T10:00:00Z"},
        turn("m4", 1000),  # all of it is gone
        hooked(RULES, "PostToolUse"), turn("m5", 1000), turn("m6", 1000),  # 100, read again once
    ]


def test_what_tiffin_added_and_how_often_it_was_read_again(tmp_path):
    rep = analyse(write_jsonl(tmp_path / "s.jsonl", lines()))
    assert {k: v for k, v in rep.own.items() if v} == {"mcp": 10 + 5, "prompts": 100, "files": 20 + 100, "answers": 20, "again": 115 + 135 + 100}
    assert "added by Tiffin AI itself" in rep.render()
    assert rep.since("2026-03-01").own == rep.own  # the same by day
    assert SessionReport.from_dict(json.loads(json.dumps(rep.to_dict()))).own == rep.own  # and from the dashboard's cache

    folder = tmp_path / "claude"
    write_jsonl(folder / "s1.jsonl", lines())
    write_jsonl(folder / "s1" / "subagents" / "agent-1.jsonl", [hooked(RULES, "SubagentStart"), turn("a1", 10), turn("a2", 10)])
    both = analyse_all([ClaudeFolder(tmp_path, folder, 1)])
    assert both.own["helpers"] == 100 and both.own["again"] == 350 + 100
    assert both.to_dict()["own"] == {"prompts": 100, "files": 120, "helpers": 100, "mcp": 15, "answers": 20, "again": 450}


def test_a_session_without_it_says_nothing(tmp_path):
    assert "Tiffin AI itself" not in analyse(write_jsonl(tmp_path / "s.jsonl", [prompt("hi"), turn("m1", 10)])).render()


def test_rules_alone_are_not_a_map(tmp_path):
    """The map is off by default, so the hook's header no longer means that there was one."""
    note = {"type": "api-request-blob", "message": {"role": "user", "content": MAP}}  # Claude Code's note of a whole request
    rep = analyse(write_jsonl(tmp_path / "s.jsonl", [
        prompt("one"), hooked(RULES), turn("m1", 10), prompt("two"), hooked(MAP), turn("m2", 10), note, prompt("three"), turn("m3", 10),
    ]))
    assert [p.with_map for p in rep.prompts] == [False, True, False]


def test_what_a_session_would_get(repo, monkeypatch):
    monkeypatch.chdir(repo.root)
    write(repo.root, ".context/core.md", "c" * 400)
    write(repo.root, ".context/rules/all.md", "---\nid: all\n---\n" + "a" * 200 + "\n")
    write(repo.root, ".context/rules/auth.md", '---\nid: auth\npaths: ["app/auth/**"]\n---\n' + "b" * 120 + "\n")
    write(repo.root, ".context/rules/mail.md", "---\nid: mail\nscope: path\ntags: [mail]\n---\n" + "d" * 80 + "\n")
    write(repo.root, ".context/rules/no-print.md", '---\nid: no-print\npaths: ["app/**"]\nenforce: {kind: grep, pattern: print}\n---\nNever sent.\n')
    assert not build_rules(repo).errors
    data = expected(repo)
    assert (data["core"], data["project_rules"], data["rules_by_file"]) == (100, 50, {"rules": 1, "tokens": 30})
    assert data["rules_by_task"] == {"rules": 1, "tokens": 20}
    assert not data["map_with_prompts"] and "it is off" in render(data, None)
    set_map_with_prompts(repo, True)
    assert "it is on" in render(expected(repo), None)

    # The MCP part is what the server really answers.
    server = Client(repo.root)
    try:
        told = server.start()["instructions"]
        tools = server.request("tools/list")["tools"]
    finally:
        server.proc.kill()
        server.proc.wait()
    mcp = expected(repo)["mcp"]
    assert mcp["instructions"] == -(-len(told) // 4) and set(mcp["definitions"]) == {t["name"] for t in tools} == {"get_context", "map_files", "expand", "search", "check"}

    r = runner.invoke(app, ["labs", "overhead"])
    assert r.exit_code == 0 and "There are no Claude Code sessions" in r.output
    write_jsonl(claude_project_dir(repo.root) / "s.jsonl", lines())
    shown = json.loads(runner.invoke(app, ["labs", "overhead", "--json", "--days", "3650"]).output)
    assert shown["measured"]["again"] == 350 and shown["expected"] == expected(repo)
    text = runner.invoke(app, ["labs", "overhead", "--days", "3650"]).output
    assert "estimated" in text and "read again on later turns" in text and "sav" not in text.lower()
