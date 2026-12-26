"""What the editor's pages show: the same answers as the commands, as data, and nothing left behind by looking."""

import io
import json
import os
import time
from datetime import date, timedelta

import pytest
from typer.testing import CliRunner

from tiffinai import cli, panels, report
from tiffinai.cli import app
from tiffinai.engine import ELSEWHERE, Engine
from tiffinai.hooks import prompt_hook
from tiffinai.project import CONTEXT_HEADER, Project
from tiffinai.replay import Flagged, Hit, Replay
from tiffinai.report import claude_project_dir
from tiffinai.settings import set_counting, set_delivery, set_map_with_prompts
from tiffinai.text import estimate_tokens

from .conftest import write
from .test_overhead import hooked
from .test_report import prompt, result, session_lines, turn, write_jsonl
from .test_rework import BAD, edit, rule
from .test_suggest import MIGRATION, NO_PRINT, VENDOR, drafts, shop  # noqa: F401 - shop is a fixture

runner = CliRunner()


def everything(root) -> dict:
    """Every file of a folder with its contents, .git included."""
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def run(project: Project, monkeypatch, *args: str):
    monkeypatch.chdir(project.root)
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    return runner.invoke(app, list(args))


def guidance(project: Project, name: str, text: str, **fields) -> None:
    head = "".join(f"{k}: {json.dumps(v)}\n" for k, v in fields.items())
    write(project.root, f".context/rules/{name}.md", f"---\nid: {name}\n{head}---\n{text}\n")


def test_the_engine_answers_all_of_them(repo):
    out = io.StringIO()
    engine = Engine(repo, out, io.StringIO())
    asked = {"context/preview": {"task": "x"}, "suggest/add": {"ids": ["x"]}}
    for n, method in enumerate(["initialize", *(m for m, (module, _) in ELSEWHERE.items() if module == "panels")]):
        engine.handle(json.dumps({"jsonrpc": "2.0", "id": n, "method": method, "params": asked.get(method, {})}))
    answers = [json.loads(line) for line in out.getvalue().splitlines()]
    assert len(answers) == 7 and all(isinstance(a["result"], dict) for a in answers), answers


# --- setup ---


def test_the_preview_of_init_is_what_init_does_and_writes_nothing(repo, monkeypatch):
    write(repo.root, ".mcp.json", json.dumps({"mcpServers": {"other": {"command": "x"}}}))
    before = everything(repo.root)
    seen = panels.init_preview(repo, {})
    assert everything(repo.root) == before
    assert seen["ok"] and seen["root"] == str(repo.root)
    said = [line.strip() for line in run(repo, monkeypatch, "init", "--dry-run").output.splitlines()]
    assert everything(repo.root) == before
    for change in seen["changes"]:  # the command line leaves out what a name says by itself; a page has room for it
        line = f"{change['action']} {change['path']}"
        assert change["why"] and any(s == line or s == f"{line}: {change['why']}" for s in said), change
    assert {"action": "change", "path": ".mcp.json", "why": "the tiffinai MCP server"} in seen["changes"]
    assert any(".tiffinai/, which git ignores" in n for n in seen["notes"]) and any("tiffinai uninstall" in n for n in seen["notes"])
    assert any("approve" in n for n in seen["notes"])

    assert run(repo, monkeypatch, "init").exit_code == 0
    after = everything(repo.root)
    new = {p for p in after if p not in before and not p.startswith((".tiffinai/", ".git/"))}
    assert new == {c["path"] for c in seen["changes"] if c["action"] == "create"}
    assert {p for p in before if not p.startswith(".git/") and before[p] != after[p]} == {".mcp.json"}
    assert panels.init_preview(repo, {})["changes"] == []  # it is set up


def test_the_preview_follows_the_options(repo):
    paths = lambda **options: {c["path"] for c in panels.init_preview(repo, options)["changes"]}  # noqa: E731
    bare = paths(hooks=False, mcp=False)
    assert ".context/core.md" in bare and not {".mcp.json", ".claude/settings.json", ".codex/hooks.json"} & bare
    assert {".mcp.json", ".claude/settings.json"} <= paths(codex=False) and not any(p.startswith(".codex/") for p in paths(codex=False))
    assert not any("approve" in n for n in panels.init_preview(repo, {"hooks": False, "mcp": False})["notes"])
    assert ".context/settings.json" in paths(autoImport=False)


def test_a_file_init_cannot_change_is_an_error(repo):
    write(repo.root, ".claude/settings.json", "{not json")
    seen = panels.init_preview(repo, {})
    assert seen["ok"] is False and "would stop here" in seen["error"]
    assert panels.init_preview(repo, {"hooks": False})["ok"]


# --- the context of a task ---

TASK = "Fix the session timeout in the login flow"


@pytest.fixture
def told(repo) -> Project:
    write(repo.root, ".context/core.md", "Python shop. Run pytest.\n")
    guidance(repo, "everywhere", "Keep functions small.")
    guidance(repo, "sessions", "A session timeout is in minutes.", scope="path", description="Session timeout units")
    guidance(repo, "mail", "Send mail through the queue.", scope="path", description="Mail delivery")
    guidance(repo, "docs", "Write docs for beginners.", paths=["docs/**"], description="Guides")
    write(repo.root, ".context/rules/no-print.md", "---\nid: no-print\npaths: ['app/**']\nenforce: {kind: grep, pattern: 'print'}\n---\nNo print.\n")
    return repo


def why(preview: dict, part: str) -> dict:
    return {r["id"]: r["why"] for r in preview[part]}


def test_the_context_says_what_a_prompt_brings_and_why_not_the_rest(told):
    before = everything(told.root)
    seen = panels.context_preview(told, {"task": TASK})
    assert everything(told.root) == before  # there is no index yet, and looking makes none in the project
    assert (seen["delivery"], seen["budget"], seen["map"], seen["left_out"]) == ("legacy", 1500, [], [])
    assert why(seen, "rules") == {"everywhere": "applies everywhere", "sessions": "matches the task text"}
    assert why(seen, "not_sent") == {
        "docs": "comes when a file it is about is opened or edited", "mail": "is not about this task",
        "no-print": "is checked as code, not sent as text",
    }
    [everywhere] = [r for r in seen["rules"] if r["id"] == "everywhere"]
    assert everywhere["source"] == ".context/rules/everywhere.md" and everywhere["tokens"] == estimate_tokens("Keep functions small.")
    assert seen["core_tokens"] == estimate_tokens("Python shop. Run pytest.") and seen["tokens"] == estimate_tokens(seen["text"])
    assert "deliver" not in json.dumps([seen["rules"], seen["not_sent"], seen["left_out"]])  # a preview sends nothing


def hook_says(project: Project, text: str) -> str:
    out = io.StringIO()
    event = {"prompt": text, "cwd": str(project.root), "session_id": str(time.time_ns())}
    assert prompt_hook(io.StringIO(json.dumps(event)), out) == 0
    return json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"] if out.getvalue() else ""


@pytest.mark.parametrize("chosen", ["legacy", "comprehensive", "balanced", "minimal", "enforcement-only"])
def test_the_context_is_what_the_hook_sends(told, monkeypatch, chosen):
    assert run(told, monkeypatch, "build").exit_code == 0
    set_delivery(told, chosen)
    for task in (TASK, "fix login"):  # the second is too short to bring anything
        seen = panels.context_preview(told, {"task": task})
        sent = hook_says(told, task)
        assert sent.removeprefix(CONTEXT_HEADER).strip() == seen["text"].strip(), task
    assert panels.context_preview(told, {"task": TASK})["delivery"] == chosen


def test_the_reasons_when_a_delivery_or_a_short_prompt_sends_none(told):
    short = panels.context_preview(told, {"task": "fix login"})
    assert short["text"] == "" and short["tokens"] == short["core_tokens"] == 0 and short["rules"] == []
    assert "under 12 characters" in why(short, "not_sent")["everywhere"] and "is opened" in why(short, "not_sent")["docs"]
    guidance(told, "strict", "Never log a password.", priority="must")
    set_delivery(told, "minimal")
    minimal = panels.context_preview(told, {"task": TASK})
    assert list(why(minimal, "rules")) == ["strict"] and "only sends rules of priority must" in why(minimal, "not_sent")["everywhere"]
    set_delivery(told, "enforcement-only")
    none = panels.context_preview(told, {"task": TASK})
    assert none["rules"] == none["left_out"] == [] and none["text"] == "" and none["budget"] == 0
    assert why(none, "not_sent")["everywhere"] == why(none, "not_sent")["docs"] == "the enforcement-only delivery sends no rules by itself"
    assert why(none, "not_sent")["no-print"] == "is checked as code, not sent as text"


def test_every_rule_over_the_budget_is_named(repo):
    for n in range(14):  # `route` names eight of those that don't fit
        guidance(repo, f"long-{n:02}", f"{n} " + "words " * 220)
    seen = panels.context_preview(repo, {"task": TASK})
    assert len(seen["left_out"]) == 8 and len(seen["rules"]) + 8 + len(seen["not_sent"]) == 14 and seen["not_sent"]
    assert {*why(seen, "left_out").values(), *why(seen, "not_sent").values()} == {"did not fit the budget"}


def test_a_rule_that_claude_reads_itself(repo, monkeypatch):
    write(repo.root, "CLAUDE.md", "# Rules\n\n- Always validate the session token before use.\n")
    write(repo.root, ".context/settings.json", '{"auto_import": true}')
    seen = panels.context_preview(repo, {"task": "validate the session token"})
    assert seen["not_sent"] and set(why(seen, "not_sent").values()) == {"Claude Code reads its file itself"}
    assert {r["source"] for r in seen["not_sent"]} == {"CLAUDE.md"} and "token" not in seen["text"]


def test_the_map_is_there_when_the_project_sends_it(told, monkeypatch):
    assert run(told, monkeypatch, "build").exit_code == 0
    set_map_with_prompts(told, True)
    seen = panels.context_preview(told, {"task": TASK})
    assert hook_says(told, TASK).removeprefix(CONTEXT_HEADER).strip() == seen["text"].strip()
    assert "app/auth/session.py" in seen["map"] and "app/auth/session.py" in seen["text"]


# --- insights ---


def test_insights_without_any_data_say_so_and_leave_nothing(repo):
    before = everything(repo.root)
    seen = panels.insights_get(repo, {})
    assert everything(repo.root) == before
    assert seen["days"] == 30 and seen["since"] == (date.today() - timedelta(days=29)).isoformat() and seen["errors"] == {}
    assert seen["rework"]["block"]["rules"] == [] and seen["rework"]["counting"] is True
    assert seen["usage"] is None and seen["overhead"]["measured"] is None and seen["overhead"]["sessions"] == 0
    set_counting(False)
    assert panels.insights_get(repo, {})["rework"]["counting"] is False


def test_insights_are_the_numbers_of_the_commands(repo, monkeypatch):
    rule(repo, "no-old-login")
    guidance(repo, "auth", "Auth helpers are pure.", paths=["app/auth/**"])
    assert edit(repo, BAD) == 2
    write_jsonl(claude_project_dir(repo.root) / "s1.jsonl", [*session_lines(), hooked(f"{CONTEXT_HEADER}\n\n" + "r" * 375), turn("z1", 10), turn("z2", 10)])
    write_jsonl(claude_project_dir(repo.root) / "s1" / "subagents" / "agent-1.jsonl", [prompt("find the session code"), turn("a1", 500)])
    days = "365"
    seen = panels.insights_get(repo, {"days": 365})
    assert seen["errors"] == {}
    assert seen["rework"] == json.loads(run(repo, monkeypatch, "rework", "--json", "--days", days).output)
    assert seen["rework"]["block"]["total"]["problems"] == 1

    said = json.loads(run(repo, monkeypatch, "labs", "overhead", "--json", "--days", days).output)
    over, expect, own = seen["overhead"], said["expected"], said["measured"]
    assert over["start"] == expect["core"] + expect["project_rules"] and over["by_file"] == expect["rules_by_file"] == {"rules": 1, "tokens": 6}
    assert over["by_task"] == expect["rules_by_task"] and over["map"] is None and over["sessions"] == 1
    assert over["mcp_start"] == expect["mcp"]["instructions"] + expect["mcp"]["names"]
    assert over["mcp_tools"] == sum(expect["mcp"]["definitions"].values()) > 0
    measured = {m["label"]: m["value"] for m in over["measured"]}
    assert measured["with your prompts"] == own["prompts"] >= 100 and measured["read again on later turns"] == own["again"]
    assert measured["in all"] == sum(v for k, v in own.items() if k != "again")

    usage = {i["label"]: i["value"] for i in seen["usage"]["items"]}
    counted = json.loads(run(repo, monkeypatch, "labs", "report", "--all", "--json", "--days", days).output)
    assert seen["usage"]["sessions"] == counted["sessions"] == 1
    assert usage["Prompts you typed"] == counted["prompts"] == 4 and usage["Helpers (subagents) that ran"] == counted["subagent_runs"] == 1
    assert usage["Tokens in all"] == counted["total_tokens"] and usage["Model turns"] == counted["turns"]
    assert usage["Tokens in all"] == sum(v for k, v in usage.items() if k.startswith(("Tokens read", "Tokens written", "Tokens the model")))

    whole = json.dumps(seen).lower()
    for private in ("login redirect", "invoice", "app/auth", ".py", "old_login", "saved", "savings"):  # numbers, and nothing that was written
        assert private not in whole, private
    set_map_with_prompts(repo, True)
    assert panels.insights_get(repo, {"days": 365})["overhead"]["map"] == 500


def test_sessions_from_before_the_period_are_not_counted(repo):
    path = write_jsonl(claude_project_dir(repo.root) / "s1.jsonl", [prompt("fix it"), turn("m1", 100), result("t1")])
    assert panels.insights_get(repo, {"days": 1})["usage"] is None  # written today, about another day
    seen = panels.insights_get(repo, {"days": 1})["overhead"]
    assert seen["measured"] == [] and seen["sessions"] == 0  # there are transcripts, and nothing in them to measure
    old = time.time() - 400 * 86400
    os.utime(path, (old, old))
    assert panels.insights_get(repo, {"days": 365})["usage"] is None


def test_one_part_that_fails_leaves_the_others(repo, monkeypatch):
    write_jsonl(claude_project_dir(repo.root) / "s1.jsonl", session_lines())
    write(repo.root, ".tiffinai/rework.db", "not a database")
    seen = panels.insights_get(repo, {"days": 365})
    assert seen["rework"] is None and "could not be read" in seen["errors"]["rework"] and list(seen["errors"]) == ["rework"]
    assert seen["usage"]["sessions"] == 1 and seen["overhead"]["sessions"] == 1

    def broken(*_args, **_more):
        raise OSError("disk gone")

    monkeypatch.setattr(report, "analyse_all", broken)
    seen = panels.insights_get(repo, {})
    assert seen["usage"] is None and "disk gone" in seen["errors"]["usage"]
    assert seen["overhead"]["measured"] is None and "not measured" in seen["errors"]["overhead"]  # not "no sessions"


def test_the_days_stay_within_a_year(repo, monkeypatch):
    monkeypatch.setattr(panels, "_overhead", lambda *_: None)
    assert [panels.insights_get(repo, {"days": d})["days"] for d in (None, 1, 9999, -5)] == [30, 1, 365, 1]


# --- suggestions ---


def test_the_brief_names_what_an_agent_would_read(shop, repo, monkeypatch):  # noqa: F811
    before = everything(shop.root)
    seen = panels.suggest_brief(shop, {})
    assert everything(shop.root) == before
    [file] = seen["files"]
    assert file["path"] == "CLAUDE.md" and file["tokens"] > 10 and seen["existing"] == [] and not seen["drafts_exist"]
    assert "Run `tiffinai suggest`" in seen["prompt"]
    assert run(shop, monkeypatch, "init", "--no-hooks", "--no-mcp").exit_code == 0
    write(shop.root, ".tiffinai/drafts.json", drafts(NO_PRINT))
    assert panels.suggest_add(shop, {"ids": ["no-print"]})["ok"]  # from the file the agent was asked to write
    seen = panels.suggest_brief(shop, {})
    assert seen["drafts_exist"] and seen["drafts_file"] == str(shop.root / ".tiffinai/drafts.json") and seen["existing"] == ["no-print"]
    assert panels.suggest_brief(repo, {})["files"] == []


def test_drafts_come_back_tested_and_nothing_is_saved(shop):  # noqa: F811
    before = everything(shop.root)
    wrong = {**VENDOR, "id": "made-up", "quote": "Always write the tests first, before the code."}
    seen = panels.suggest_test(shop, {"text": drafts(NO_PRINT, MIGRATION, wrong, guidance=[{"quote": "Keep functions small.", "reason": "judgment"}])})
    assert everything(shop.root) == before and seen["ok"]
    ok, migration, refused = seen["suggestions"]
    assert ok["problem"] == "" and ok["source"] == "CLAUDE.md" and "New lines like" in ok["flags"] and "mode: trial" in ok["text"]
    assert ok["rule"]["literal"] == "print()" and ok["rule"]["kind"] == "grep" and ok["rule"]["trial"] is True
    assert ok["past"]["commits"] == 4 and ok["past"]["flagged_total"] == 1 and ok["past"]["flagged"][0]["subject"] == "Debug the cart"
    assert ok["past"]["flagged"][0]["hits"] == [{"file": "app/cart.py", "line": 2, "text": "print(total)"}] and ok["noisy"] is False
    assert migration["rule"]["kind"] == "change" and migration["past"]["whole"] and any("on its own" in n for n in migration["past"]["notes"])
    assert "is not in the project's instructions" in refused["problem"]
    assert refused["rule"] is None and refused["past"] is None and refused["text"] == refused["flags"] == ""
    assert seen["guidance"] == [{"quote": "Keep functions small.", "reason": "judgment"}]
    assert panels.suggest_test(shop, {"text": drafts(NO_PRINT), "n": 0})["suggestions"][0]["past"] is None


def test_the_picked_ones_are_saved_on_trial(shop):  # noqa: F811
    write(shop.root, "d.json", drafts(NO_PRINT, VENDOR))
    seen = panels.suggest_add(shop, {"file": "d.json", "ids": ["no-print"]})
    assert seen == {"ok": True, "saved": [".context/rules/no-print.md"]}
    assert "mode: trial" in (shop.root / ".context/rules/no-print.md").read_text(encoding="utf-8")
    assert not (shop.root / ".context/rules/vendor-frozen.md").exists()
    again = panels.suggest_add(shop, {"file": "d.json", "ids": ["no-print"]})
    assert again["ok"] is False and "can't be added" in again["error"]
    for ids in (None, [], "no-print", [1], [""]):
        assert panels.suggest_add(shop, {"file": "d.json", "ids": ids}) == {"ok": False, "error": "Say which drafts to add."}


def test_drafts_that_cannot_be_read_say_why(shop, repo):  # noqa: F811
    write(shop.root, "bad.json", "{")
    write(shop.root, "big.json", " " * 1_000_001)
    (shop.root / "odd.json").write_bytes(b"\xff\xfe\x00")
    for params, said in (
        ({"file": "bad.json"}, "not valid JSON"), ({"file": "big.json"}, "larger than 1 MB"), ({"file": "odd.json"}, "not UTF-8"),
        ({"file": "nowhere.json"}, "no drafts in"), ({"file": "app"}, "no drafts in"), ({}, "no drafts in"), ({"text": "[1]"}, 'a list called "checks"'),
    ):
        for answer in (panels.suggest_test(shop, params), panels.suggest_add(shop, {**params, "ids": ["x"]})):
            assert answer["ok"] is False and said in answer["error"], (params, answer)
    assert "no instructions" in panels.suggest_test(repo, {"text": drafts(NO_PRINT)})["error"]


def test_control_characters_in_a_draft_are_written_out(shop):  # noqa: F811
    [one] = panels.suggest_test(shop, {"text": drafts({**NO_PRINT, "id": "\x1b[2Jx", "quote": "never \u202e print"})})["suggestions"]
    assert "\x1b" not in json.dumps(one, ensure_ascii=False) and "\u202e" not in one["quote"]


def test_a_long_replay_is_cut_and_still_counted():
    hits = [Hit("a.py", n, "x" * 500) for n in range(1, 9)]
    past = Replay("r", 200, 120, 90, [Flagged(f"c{n}", "2026-01-01", "s" * 300, hits) for n in range(60)], today=3, today_files=2)
    seen = panels.replay_json(past)
    assert len(seen["flagged"]) == 50 and len(seen["flagged"][0]["hits"]) == 5 and len(seen["flagged"][0]["hits"][0]["text"]) == 200
    assert (seen["flagged_total"], seen["lines_total"], seen["today"], seen["today_files"]) == (60, 480, 3, 2)
    assert any("newest 50 of the 60" in n for n in seen["notes"]) and any("only new lines" in n for n in seen["notes"])
    assert "no commits" in panels.replay_json(Replay("r", 200, 0, 0))["notes"][0]
    assert "nothing about the rule" in panels.replay_json(Replay("r", 200, 5, 0))["notes"][0]
    assert "misses it" in panels.replay_json(Replay("r", 200, 5, 5))["notes"][0]
    assert seen["whole"] is False
