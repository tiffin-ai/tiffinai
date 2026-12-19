"""`tiffinai settings delivery`: how much guidance the hooks send by themselves. Legacy, the default, is what
they always sent; the checks run the same in every delivery."""

import io
import json

from typer.testing import CliRunner

from tiffinai.cli import app
from tiffinai.hooks import file_hook
from tiffinai.settings import delivery, project_file, set_delivery

from .conftest import write
from .test_session import talk  # noqa: F401 - the fixture

runner = CliRunner()
LONG = " ".join(["Every handler in auth validates its input and logs the outcome with the request id."] * 30)  # ~640 tokens


def long_rules(repo, n=3, prefix="auth"):
    for i in range(n):
        write(repo.root, f".context/rules/{prefix}-{i}.md", f"---\nid: {prefix}-long-{i}\npaths: [app/auth/**]\n---\n{i}: {LONG}\n")
    assert runner.invoke(app, ["build"]).exit_code == 0


def test_legacy_unless_the_project_chose_another(repo, monkeypatch):
    monkeypatch.chdir(repo.root)
    assert delivery(repo) == "legacy"
    write(repo.root, ".context/settings.json", '{"delivery": "turbo"}')
    assert delivery(repo) == "legacy"  # a value this version doesn't know
    done = runner.invoke(app, ["settings", "delivery", "balanced"])
    assert done.exit_code == 0 and "balanced" in done.output and delivery(repo) == "balanced"
    assert json.loads(project_file(repo).read_text())["delivery"] == "balanced"
    assert runner.invoke(app, ["settings", "delivery", "turbo"]).exit_code != 0
    assert runner.invoke(app, ["settings", "map", "balanced"]).exit_code != 0
    assert delivery(repo) == "balanced"


def test_legacy_sends_what_didnt_fit_when_a_file_is_opened_again(repo, talk):  # noqa: F811
    long_rules(repo)
    first = talk(read="app/auth/login.py")
    assert first.count("auth-long-") == 2  # 1,500 tokens hold two of them
    assert talk(read="app/auth/login.py").count("auth-long-") == 1  # the third comes with the file again


def test_other_deliveries_send_a_files_rules_once(repo, talk):  # noqa: F811
    long_rules(repo)
    set_delivery(repo, "balanced")
    assert talk(read="app/auth/login.py").count("auth-long-") == 1  # 600 tokens: the first only
    assert talk(read="app/auth/login.py") == ""  # opened again
    assert talk(edit="app/auth/login.py") == ""  # and edited: nothing new
    assert "auth-long-" in talk(read="app/auth/session.py")  # another file they cover brings what didn't fit
    write(repo.root, ".context/rules/auth-0.md", f"---\nid: auth-long-0\npaths: [app/auth/**]\n---\nchanged: {LONG}\n")
    assert runner.invoke(app, ["build"]).exit_code == 0
    assert "changed:" in talk(read="app/auth/login.py")  # a rule that changed is sent again


def test_a_helper_and_a_compacted_conversation_start_again(repo, talk, tmp_path):  # noqa: F811
    long_rules(repo, n=1)
    set_delivery(repo, "balanced")
    transcript = tmp_path / "t.jsonl"
    transcript.write_text('{"type":"user"}\n')
    log = {"transcript_path": str(transcript)}
    assert "auth-long-0" in talk(read="app/auth/login.py", **log)
    assert talk(read="app/auth/login.py", **log) == ""
    assert "auth-long-0" in talk(read="app/auth/login.py", agent_id="helper-1", agent_type="general-purpose", **log)
    with transcript.open("a") as fh:
        fh.write('{"type":"system","subtype":"compact_boundary"}\n')
    assert "auth-long-0" in talk(read="app/auth/login.py", **log)


def test_minimal_sends_only_what_must_be_followed(repo, talk):  # noqa: F811
    write(repo.root, ".context/rules/must.md", "---\nid: always-must\nscope: global\npriority: must\n---\nNever log card numbers.\n")
    write(repo.root, ".context/rules/should.md", "---\nid: always-should\nscope: global\npriority: should\n---\nPrefer small functions.\n")
    assert runner.invoke(app, ["build"]).exit_code == 0
    set_delivery(repo, "minimal")
    sent = talk(prompt="fix the session timeout in login")
    assert "always-must" in sent and "always-should" not in sent and "Project core" in sent


def test_enforcement_only_sends_no_guidance_and_still_checks(repo, talk, monkeypatch):  # noqa: F811
    write(repo.root, ".context/rules/no-print.md", "---\nid: no-print\npaths: ['app/**']\nenforce: {kind: grep, pattern: 'print\\('}\n---\nNo print.\n")
    assert runner.invoke(app, ["build"]).exit_code == 0
    set_delivery(repo, "enforcement-only")
    assert talk(prompt="fix the session timeout in login") == ""
    assert talk(read="app/auth/login.py") == ""
    write(repo.root, "app/auth/login.py", "print('x')\n")
    event = {"session_id": "s1", "cwd": str(repo.root), "tool_name": "Write", "tool_input": {"file_path": str(repo.root / "app/auth/login.py"), "content": "print('x')\n"}}
    err = io.StringIO()
    assert file_hook(io.StringIO(json.dumps(event)), err, io.StringIO()) == 2
    assert "no-print" in err.getvalue()
