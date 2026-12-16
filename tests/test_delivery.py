"""What the hooks send: each thing once, only what fits, and nothing marked as sent that wasn't."""

import io
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from typer.testing import CliRunner

from tiffinai.cli import app
from tiffinai.compile import build_rules
from tiffinai.hooks import LIMIT, file_hook, helper_hook, prompt_hook
from tiffinai.index import Index
from tiffinai.route import DEFAULT_BUDGET, MAP_SHARE, build_context
from tiffinai.session import Sent
from tiffinai.settings import set_map_with_prompts
from tiffinai.text import estimate_tokens

from .conftest import commit, git, write

runner = CliRunner()
TASK = "fix the session timeout in the login flow"
BOUNDARY = '{"type":"system","subtype":"compact_boundary"}\n'


def rule(repo, name, text, meta="scope: global"):
    write(repo.root, f".context/rules/{name}.md", f"---\nid: {name}\n{meta}\n---\n{text}\n")


class Claude:
    """Runs the hooks the way Claude Code does in one session, and gives back what the agent is told."""

    def __init__(self, repo, folder):
        self.repo = repo
        self.transcript = folder / "s1.jsonl"
        self.transcript.write_text('{"type":"user"}\n', encoding="utf-8")

    def send(self, hook, **event):
        out, err = io.StringIO(), io.StringIO()
        event = {"session_id": "s1", "cwd": str(self.repo.root), "transcript_path": str(self.transcript), **event}
        args = (io.StringIO(json.dumps(event)), *((err, out) if hook is file_hook else (out,)))
        code = hook(*args)
        assert code in (0, 2)
        return err.getvalue() if code == 2 else json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"] if out.getvalue() else ""

    def prompt(self, text=TASK, **event):
        return self.send(prompt_hook, prompt=text, **event)

    def file(self, rel, tool="Read", **event):
        tool_input = {"file_path": str(self.repo.root / rel)}
        if tool != "Read":  # as Claude Code sends it: what the tool wrote
            tool_input["content"] = (self.repo.root / rel).read_text(encoding="utf-8")
        return self.send(file_hook, tool_name=tool, tool_input=tool_input, **event)

    def helper(self, agent, kind="general-purpose"):
        return self.send(helper_hook, agent_id=agent, agent_type=kind)

    def compact(self, agent=None):
        path = self.transcript if not agent else self.transcript.with_suffix("") / "subagents" / f"agent-{agent}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(BOUNDARY)


@pytest.fixture
def claude(repo, tmp_path):
    write(repo.root, ".context/core.md", "# Project core\nUse pytest.\n")
    rule(repo, "everywhere", "Ask before adding a package.")
    rule(repo, "auth", "Sessions expire after 30 minutes.", 'paths: ["app/auth/**"]')
    assert not build_rules(repo).errors
    return Claude(repo, tmp_path)


# --- the budget -----------------------------------------------------------------------------------------


def test_rules_do_not_grow_into_the_room_the_map_leaves(repo):
    for n in range(30):
        rule(repo, f"r{n:02}", "word " * 60)
    assert not build_rules(repo).errors
    with Index(repo.db_path) as index:
        without = build_context(repo, index, TASK, with_map=False)
    sent = sum(p.chunk.tokens + 6 for p in without.picked)
    assert sent <= DEFAULT_BUDGET - MAP_SHARE and without.overflow  # more rules apply, and still they stay out
    assert without.tokens < DEFAULT_BUDGET


def test_sending_core_once_does_not_make_room_for_more_rules(repo):
    write(repo.root, ".context/core.md", "core " * 200)
    for n in range(30):
        rule(repo, f"r{n:02}", "word " * 60)
    assert not build_rules(repo).errors
    core = repo.core_text()
    with Index(repo.db_path) as index:
        first = build_context(repo, index, TASK, with_map=False)
        second = build_context(repo, index, TASK, with_map=False, told=lambda name, _text: name == "core")
    assert first.core == core and second.core == ""
    assert [p.chunk.id for p in first.picked] == [p.chunk.id for p in second.picked]


def test_rules_sent_before_take_no_room_from_the_others(repo, claude):
    for n in range(20):
        rule(repo, f"r{n:02}", f"{n} " + "word " * 60)
    assert not build_rules(repo).errors
    first, second = claude.prompt(), claude.prompt()
    had, later = ({n for n in range(20) if f"- [r{n:02}]" in text} for text in (first, second))
    assert had and later and not had & later  # what didn't fit comes next, and isn't kept out by what was sent
    assert had | later == set(range(20))


# --- sent means sent ------------------------------------------------------------------------------------


def test_what_could_not_be_written_is_sent_next_time(repo, claude):
    class Closed(io.StringIO):
        def write(self, _text):
            raise BrokenPipeError

    event = {"session_id": "s1", "cwd": str(repo.root), "prompt": TASK}
    assert prompt_hook(io.StringIO(json.dumps(event)), Closed()) == 0
    assert "Project core" in claude.prompt() and claude.prompt() == ""
    opened = {**event, "tool_name": "Read", "tool_input": {"file_path": str(repo.root / "app/auth/login.py")}}
    assert file_hook(io.StringIO(json.dumps(opened)), io.StringIO(), Closed()) == 0
    assert "Sessions expire" in claude.file("app/auth/login.py") and claude.file("app/auth/login.py") == ""


@pytest.mark.parametrize("fault", ["short write", "flush failure"])
@pytest.mark.parametrize("kind", ["prompt", "helper", "read", "blocking edit"])
def test_a_failed_delivery_retries_a_changed_version(repo, claude, kind, fault):
    class BrokenOutput(io.StringIO):
        def write(self, text):
            return super().write(text[:len(text) // 2] if fault == "short write" else text)

        def flush(self):
            if fault == "flush failure":
                raise BrokenPipeError
            super().flush()

    event = {"session_id": "s1", "cwd": str(repo.root)}
    rel = "app/auth/login.py"
    if kind == "prompt":
        deliver, hook, details = claude.prompt, prompt_hook, {"prompt": TASK}
    elif kind == "helper":
        deliver, hook = lambda: claude.helper("h1"), helper_hook
        details = {"agent_id": "h1", "agent_type": "general-purpose"}
    else:
        tool = "Edit" if kind == "blocking edit" else "Read"
        deliver, hook = lambda: claude.file(rel, tool), file_hook
        details = {"tool_name": tool, "tool_input": {"file_path": rel}}
        if tool == "Edit":
            rule(repo, "no-print", "Use logging.", "enforce: {kind: grep, pattern: 'print'}")
            write(repo.root, rel, "print(1)\n")
            details["tool_input"]["content"] = "print(1)\n"

    if hook is file_hook:
        assert "Sessions expire" in deliver()
        replacement = "New session timeout."
        rule(repo, "auth", replacement, 'paths: ["app/auth/**"]')
    else:
        assert "Use pytest." in deliver()
        replacement = "Use unittest."
        write(repo.root, ".context/core.md", f"# Project core\n{replacement}\n")

    stream = BrokenOutput()
    streams = (stream, io.StringIO()) if kind == "blocking edit" else (
        (io.StringIO(), stream) if hook is file_hook else (stream,)
    )
    assert hook(io.StringIO(json.dumps({**event, **details})), *streams) == 0
    assert replacement in deliver()
    assert replacement not in deliver()


def test_a_core_read_hint_leaves_the_full_text_eligible_for_retry(repo, claude):
    core = "# Project core\n" + "Current core. " * 640 + "\nEnd of the current core.\n"
    write(repo.root, ".context/core.md", core)
    for n in range(12):
        write(repo.root, f".context/rules/broken-{n}.md", "---\nunclosed: [\n---\n")
    first = claude.prompt()
    assert "Read .context/core.md" in first and "End of the current core." not in first
    assert "End of the current core." in claude.prompt()
    assert "End of the current core." not in claude.prompt()


def test_a_file_rule_read_hint_keeps_the_last_delivered_instructions(repo, claude):
    path = repo.context_dir / "rules/auth.md"
    original = path.read_bytes()
    rel = "app/auth/login.py"
    assert "Sessions expire" in claude.file(rel)
    rule(repo, "auth", "Oversized text. " * 500, 'paths: ["app/auth/**"]')
    assert "too long to send" in claude.file(rel)
    assert claude.file(rel) == ""
    path.write_bytes(original)
    assert claude.file(rel) == ""


def test_an_expired_hook_cannot_finish_a_new_hooks_claim(repo, monkeypatch):
    stopped = Sent(repo, "s1")
    assert stopped.claim("rule", "text")  # and then nothing: neither confirmed nor released
    after = Sent(repo, "s1")
    try:
        assert not after.claim("rule", "new text")
        later = time.time() + 120
        monkeypatch.setattr("tiffinai.session.time.time", lambda: later)
        assert after.claim("rule", "new text")
        stopped.confirm()
        assert not after.told("rule", "new text")
        after.confirm()
        assert after.told("rule", "new text") and not after.claim("rule", "new text")
        assert not after.told("rule", "text")
    finally:
        stopped.close()
        after.close()


def test_returning_to_a_branch_resends_restored_text_to_each_agent(repo, claude):
    def write_version(version):
        write(repo.root, ".context/core.md", f"# Core\nCore from {version}.\n")
        rule(repo, "auth", f"Auth from {version}.", 'paths: ["app/auth/**"]')
        rule(repo, "global", f"Global from {version}.")

    git(repo.root, "switch", "-qc", "rules-a")
    rule(repo, "stable-file", "Stable file rule.", 'paths: ["app/auth/**"]')
    write_version("A")
    git(repo.root, "add", "-f", "--", ".context")
    git(repo.root, "commit", "-qm", "Keep rule version A")
    git(repo.root, "switch", "-qc", "rules-b")
    write_version("B")
    git(repo.root, "add", "-f", "--", ".context")
    git(repo.root, "commit", "-qm", "Keep rule version B")

    for turn, version in enumerate(("A", "B", "A")):
        git(repo.root, "switch", "-q", f"rules-{version.lower()}")
        helper = {"agent_id": "h1", "agent_type": "general-purpose"}
        main = claude.prompt() + claude.file("app/auth/login.py")
        resumed = claude.helper("h1") + claude.file("app/auth/login.py", **helper)
        for said in (main, resumed):
            assert all(f"{kind} from {version}." in said for kind in ("Core", "Auth", "Global"))
            assert ("Stable file rule." in said) == (turn == 0)
            assert ("Ask before adding" in said) == (turn == 0)
        fork = {"agent_id": "f1", "agent_type": "fork"}
        if turn == 1:
            assert claude.helper("f1", "fork") == claude.file("app/auth/login.py", **fork) == ""
        elif turn == 2:
            said = claude.file("app/auth/login.py", **fork)
            assert all(f"{kind} from A." in said for kind in ("Core", "Auth", "Global"))
            assert "Stable file rule." not in said and "Ask before adding" not in said


def test_reverting_a_manual_edit_resends_the_rule_once(repo, claude):
    path = repo.context_dir / "rules/auth.md"
    original = path.read_bytes()
    assert "Sessions expire" in claude.file("app/auth/login.py")
    rule(repo, "auth", "New timeout.", 'paths: ["app/auth/**"]')
    assert "New timeout." in claude.file("app/auth/login.py")
    path.write_bytes(original)
    with ThreadPoolExecutor(2) as pool:
        said = "".join(pool.map(claude.file, ["app/auth/login.py", "app/auth/session.py"]))
    assert said.count("Sessions expire") == 1 and "New timeout." not in said
    assert claude.file("app/auth/login.py") == ""


def test_a_failing_check_does_not_lose_the_rules(repo, claude, monkeypatch):
    rule(repo, "no-print", "No print.", "enforce: {kind: grep, pattern: 'print'}")
    assert not build_rules(repo).errors

    def broken(*_args):
        raise RuntimeError("no")

    monkeypatch.setattr("tiffinai.checks.check", broken)
    assert "Sessions expire" in claude.file("app/auth/login.py", "Edit")


def test_a_failing_rule_lookup_marks_nothing_and_still_reports_the_violation(repo, claude, monkeypatch):
    rule(repo, "no-print", "No print.", "enforce: {kind: grep, pattern: 'print'}")
    assert not build_rules(repo).errors
    write(repo.root, "app/auth/login.py", "print(1)\n")
    with monkeypatch.context() as m:
        m.setattr("tiffinai.route.rules_for_file", lambda *_args: 1 / 0)
        said = claude.file("app/auth/login.py", "Edit", agent_id="h", agent_type="general-purpose")
        assert "[no-print]" in said and "Project core" not in said  # its essentials were lost with the rest...
    said = claude.file("app/auth/login.py", "Edit", agent_id="h", agent_type="general-purpose")
    assert "Project core" in said and "Sessions expire" in said  # ...so they count as unsent


def test_nothing_is_longer_than_claude_code_passes_on(repo, claude):
    """Over 10,000 characters the agent only gets the first 2,000, so a longer text would be marked as sent unread."""
    write(repo.root, ".context/core.md", "Core. " * 3000)
    rule(repo, "long", "Long. " * 3000, 'paths: ["app/auth/**"]\ndescription: A very long rule')
    for n in range(12):
        rule(repo, f"r{n:02}", "word " * 200, 'paths: ["app/auth/**"]')
    assert not build_rules(repo).errors
    first = claude.prompt()
    assert len(first) <= LIMIT and "Read .context/core.md" in first
    seen = ""
    for _ in range(12):
        text = claude.file("app/auth/login.py")
        assert len(text) <= LIMIT
        seen += text
    assert "long: A very long rule (too long to send: read .context/rules/long.md)" in seen
    assert all(seen.count(f"- [r{n:02}]") == 1 for n in range(12))  # the rest came in parts, each once


def test_long_reports_leave_the_rules_for_the_next_file(repo, claude):
    rule(repo, "auth", "Sessions expire after 30 minutes. " * 60, 'paths: ["app/auth/**"]')
    rule(repo, "trial", "x", "enforce: {kind: grep, pattern: 'TODO', mode: trial, message: '" + "m" * 3000 + "'}")
    assert not build_rules(repo).errors
    write(repo.root, "app/auth/login.py", "# TODO\n" * 5)
    said = claude.file("app/auth/login.py", "Edit")
    assert len(said) <= LIMIT and "There is more: `tiffinai check`" in said and "Sessions expire" not in said
    assert "Sessions expire" in claude.file("app/auth/session.py")


def test_old_problems_that_did_not_fit_are_told_next_time(repo, claude, monkeypatch):
    write(repo.root, "lint.py", "import sys\nfor n in range(1, 41): print(f'app/auth/login.py:{n}: old {n} ' + 'x' * 400)\nsys.exit(1)\n")
    commit(repo.root, "Old problems", {"app/auth/login.py": "a = 1\n" * 40}, 1_700_500_000)
    monkeypatch.setattr("tiffinai.approval.Approvals.allows", lambda *_args: True)
    rule(repo, "lint", "x", f"paths: ['app/**']\nenforce: {{kind: lint, cmd: '\"{sys.executable}\" lint.py'}}")
    assert not build_rules(repo).errors
    write(repo.root, "app/auth/login.py", "a = 1\n" * 40 + "b = 2\n")
    told = [claude.file("app/auth/login.py", "Edit") for _ in range(4)]
    assert all(len(text) <= LIMIT for text in told) and told[0] and told[1]
    assert [sum(text.count(f": old {n} ") for text in told) for n in range(1, 41)] == [1] * 40
    assert sum(text.count("Sessions expire") for text in told) == 1


# --- side by side ---------------------------------------------------------------------------------------


def test_hooks_side_by_side_send_everything_once(repo, claude):
    with ThreadPoolExecutor(12) as pool:
        files = ["app/auth/login.py", "app/auth/session.py"] * 12
        told = "".join(pool.map(claude.file, files))
    assert told.count("Sessions expire") == 1
    with ThreadPoolExecutor(12) as pool:
        told = "".join(pool.map(lambda _n: claude.prompt(), range(12)))
    assert told.count("Use pytest.") == told.count("Ask before adding") == 1


def test_hooks_side_by_side_after_a_compaction_send_everything_once_more(repo, claude):
    """Each hook finds the compaction by itself. The last to find it must not undo what the first has sent."""
    claude.prompt()
    claude.file("app/auth/login.py")
    for _ in range(3):
        claude.compact()
        with ThreadPoolExecutor(12) as pool:
            told = "".join(pool.map(claude.file, ["app/auth/login.py", "app/auth/session.py"] * 12))
        assert told.count("Sessions expire") == told.count("Use pytest.") == 1


# --- compaction -----------------------------------------------------------------------------------------


def test_after_a_compaction_the_essentials_come_back_without_waiting_for_a_prompt(claude):
    assert "Use pytest." in claude.prompt()
    claude.compact()  # in the middle of a long request
    again = claude.file("docs/guide.md")
    assert "Use pytest." in again and "Ask before adding" in again
    assert claude.file("docs/guide.md") == claude.prompt() == ""
    claude.compact()
    assert "Use pytest." in claude.prompt()


def test_a_compaction_line_that_is_still_being_written_counts_once(claude):
    claude.prompt()
    with claude.transcript.open("a", encoding="utf-8") as fh:
        fh.write(BOUNDARY.rstrip("\n"))
    assert "Use pytest." in claude.prompt()
    with claude.transcript.open("a", encoding="utf-8") as fh:
        fh.write("\n{}\n")
    assert claude.prompt() == ""


def test_a_helpers_compaction_is_its_own(claude):
    claude.prompt()
    assert "Use pytest." in claude.helper("h1") and "Use pytest." in claude.helper("h2")
    claude.compact("h1")
    assert claude.prompt() == ""
    helper = {"agent_type": "general-purpose"}
    assert "Use pytest." in claude.file("docs/guide.md", agent_id="h1", **helper)
    assert claude.file("docs/guide.md", agent_id="h2", **helper) == ""


# --- helpers --------------------------------------------------------------------------------------------


def test_a_helper_gets_what_applies_everywhere_once(claude):
    claude.prompt()
    told = claude.helper("h1")
    assert "Use pytest." in told and "Ask before adding" in told and "Sessions expire" not in told
    assert claude.helper("h1") == ""  # Claude Code runs the hook again when it resumes a helper
    opened = claude.file("app/auth/login.py", agent_id="h1", agent_type="general-purpose")
    assert "Sessions expire" in opened and "Use pytest." not in opened
    assert "Use pytest." in claude.helper("h2", "reviewer")  # another one knows nothing of it


def test_a_helper_is_told_at_its_first_file_if_the_start_hook_is_missing(claude):
    """Projects set up with an older version have no SubagentStart hook yet."""
    told = claude.file("app/auth/login.py", agent_id="h1", agent_type="general-purpose")
    assert "Use pytest." in told and "Ask before adding" in told and "Sessions expire" in told
    assert claude.helper("h1") == ""


@pytest.mark.parametrize("kind", ["Explore", "Plan"])
def test_helpers_that_only_look_around_stay_lean(claude, kind):
    assert claude.helper("h1", kind) == ""
    told = claude.file("app/auth/login.py", agent_id="h1", agent_type=kind)
    assert "Sessions expire" in told and "Use pytest." not in told


def test_a_fork_has_what_the_conversation_had(claude):
    claude.prompt()
    claude.file("app/auth/login.py")
    assert claude.helper("f1", "fork") == ""
    assert claude.file("app/auth/login.py", agent_id="f1", agent_type="fork") == ""
    claude.compact("f1")
    again = claude.file("app/auth/login.py", agent_id="f1", agent_type="fork")
    assert "Use pytest." in again and "Sessions expire" in again


def test_a_fork_has_only_what_was_sent_before_it_started(claude):
    claude.prompt()
    assert claude.helper("f1", "fork") == ""
    claude.file("app/auth/login.py")  # sent to the main conversation afterwards
    assert "Sessions expire" in claude.file("app/auth/login.py", agent_id="f1", agent_type="fork")


def test_a_fork_resumed_after_an_upgrade_gets_the_current_rules(repo, claude):
    claude.prompt()
    old = Sent(repo, "s1", "old")
    (old.folder / f"{old.who}.fork").touch()  # recorded before the parent's new delivery state
    assert "Use pytest." in claude.helper("old", "fork")
    assert claude.helper("old", "fork") == ""


def test_the_helper_hook_never_fails(tmp_path, claude):
    for event in ("not json", "{}", json.dumps({"cwd": str(tmp_path), "agent_id": "h", "agent_type": "x"})):
        out = io.StringIO()
        assert helper_hook(io.StringIO(event), out) == 0 and out.getvalue() == ""
    assert claude.helper("", "") == ""  # Claude Code's own small jobs have no type


# --- the setting ----------------------------------------------------------------------------------------


def test_the_map_is_a_choice_of_the_project(repo, monkeypatch):
    monkeypatch.chdir(repo.root)
    assert "off" in runner.invoke(app, ["settings", "map"]).output
    assert runner.invoke(app, ["settings", "map", "on"]).exit_code == 0
    assert json.loads((repo.root / ".context/settings.json").read_text()) == {"map_with_prompts": True}
    assert not build_rules(repo).errors  # not taken for a rule
    assert runner.invoke(app, ["settings", "map", "maybe"]).exit_code != 0
    assert runner.invoke(app, ["settings", "colour", "on"]).exit_code != 0
    write(repo.root, ".context/settings.json", "{broken")
    r = runner.invoke(app, ["settings", "map", "on"])
    assert r.exit_code == 1 and "can't be read" in r.output
    assert (repo.root / ".context/settings.json").read_text() == "{broken"  # yours to mend


def test_the_commands_show_the_map_whatever_the_setting(repo, monkeypatch):
    monkeypatch.chdir(repo.root)
    runner.invoke(app, ["init"])
    for command in ("map", "route", "explain"):
        assert "app/auth/session.py" in runner.invoke(app, [command, TASK]).output
    set_map_with_prompts(repo, True)
    with Index(repo.db_path) as index:
        assert estimate_tokens(build_context(repo, index, TASK).render()) > 0


import pytest as _pytest  # noqa: E402

pytestmark = _pytest.mark.slow  # many git repos and processes: skipped by `pytest -m "not slow"`
