"""Claude Code hooks: send the project's rules when they matter, and run the checks after each edit.

- On each prompt: core.md, the rules for the whole project and those about the task. The starting map too,
  if the project turned it on.
- When a file is first opened: the rules for such files.
- When a helper (subagent) starts: core.md and the rules for the whole project, which it has no other way
  to know. It starts with a context of its own, and doesn't see what went along with your prompts.
- When the agent is about to stop: the rules about the change as a whole (`change`), which no single edit
  can be judged by. A migration missing for a model this turn changed keeps it working; what was
  missing before the turn is only told to the user.
- After an edit: the enforced rules, on the lines the edit wrote. Problems on other lines of the file were
  there before it, and block nothing.

Each rule is sent to each agent when its text changes or after its conversation was compacted.

Hooks must never block the user because of a Tiffin AI problem, so every error
is swallowed and the hook exits 0. Only real rule violations exit 2.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from typing import Any, TextIO

from .index import Index
from .profiling import ON as PROFILING
from .profiling import step
from .project import CONTEXT_DIR, CONTEXT_HEADER, CORE_FILE, Project, run_git
from .session import Sent, edited_files, record_edit, start_turn, transcript_of, turn_edits
from .text import estimate_tokens

# Each hook imports the rest of what it needs itself: Claude waits for both, and they need different parts.

MIN_PROMPT_CHARS = 12
# Claude Code gives an agent at most 10,000 characters from a hook. Of anything longer it gets the first
# 2,000 and the name of a file, so a longer text has not been sent.
LIMIT = 9_800
NOTICE_LIMIT = 1_200
# Claude Code starts these without the project's instructions, to keep looking things up cheap. So do we.
# They still get the rules for the files they open.
LEAN_HELPERS = ("Explore", "Plan", "web-fetch")
# How our messages about an edit start. `report` knows them by this.
BROKEN = "Tiffin AI found rule violations in your last edit."
UNALLOWED = "The user has not allowed the command yet."
TRIAL = "Project rules on trial found this in your last edit."
MISSING = "Tiffin AI checked your work so far as one change. The project's rules ask for more before you finish:"
EARLIER = "The project's rules also ask for more of work that was there before this turn."
FORK = "fork"  # the type of a helper that starts with the whole conversation so far


def _read_event(stream: TextIO) -> dict[str, Any]:
    try:
        data = json.loads(stream.read() or "{}")
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def _refresh_quietly(project: Project, index: Index) -> None:
    """Catch the git history up with new commits; on any problem, keep the old map."""
    try:
        from .history import refresh

        refresh(project, index)
    except Exception:  # noqa: BLE001 - a stale map beats a broken prompt
        pass


def _sent_to(project: Project, event: dict[str, Any]) -> Sent:
    """What the agent this hook runs for has been sent."""
    sent = Sent(project, event.get("session_id"), event.get("agent_id"), transcript_of(event))
    if event.get("agent_id") and event.get("agent_type") == FORK:
        sent.inherit(event.get("transcript_path"))
    return sent


def _deliver(stream: TextIO, payload: str, sent: Sent) -> bool:
    """Confirm reservations only once the complete output has been written and flushed."""
    if stream.write(payload) != len(payload):
        return False
    stream.flush()
    sent.confirm()
    return True


def _tell(stdout: TextIO, event_name: str, text: str, sent: Sent, to_user: str = "") -> bool:
    """``text`` goes to the agent; ``to_user``, if any, is shown to the user only and costs the model nothing."""
    data: dict[str, Any] = {"hookSpecificOutput": {"hookEventName": event_name, "additionalContext": text}} if text else {}
    if to_user:
        data["systemMessage"] = to_user
    return _deliver(stdout, json.dumps(data), sent)


def _claimed(context, sent: Sent, room: int = LIMIT - 100) -> str:
    """The text of a context, less what doesn't fit in ``room`` characters or another hook is sending already."""
    core_name = "core"
    if len(context.render()) > room:
        context.map, context.overflow = [], []
    if len(context.render()) > room and context.core:
        context.core = f"The project's core notes are too long to send. Read {CONTEXT_DIR}/{CORE_FILE} before you start."
        core_name = "read hint for core"
    while context.picked and len(context.render()) > room:
        context.picked.pop()
    if not context.core.strip() or not sent.claim(core_name, context.core):
        context.core = ""
    context.picked = [p for p in context.picked if sent.claim("rule " + p.chunk.id, p.chunk.render())]
    context.overflow = [p for p in context.overflow if sent.claim("summary of " + p.chunk.id, p.chunk.summary())]
    return context.render().strip()


def prompt_hook(stdin: TextIO = sys.stdin, stdout: TextIO = sys.stdout, agent: str = "claude") -> int:
    """UserPromptSubmit: add the rules for the task as extra context, and the starting map if it is on.
    ``agent``: Claude Code or Codex, which share the hook but read different instruction files themselves."""
    sent, notice = None, ""
    try:
        event = _read_event(stdin)
        prompt = str(event.get("prompt") or "")
        with step("find project"):
            project = Project.find(event.get("cwd") or None)
        if not project.has_rule_inputs:
            return 0
        try:
            with step("session"):
                start_turn(project, event.get("session_id"))
        except Exception:  # noqa: BLE001 - without it, the stop hook only tells the user what is missing
            pass
        from .compile import refresh_rules
        from .route import build_context
        from .settings import map_with_prompts

        with step("session"):
            sent = _sent_to(project, event)
        with_map = map_with_prompts(project)
        delivery = _delivery(project)
        with Index(project.db_path) as index:
            with step("refresh rules"):
                refresh_rules(project, index)
            with step("notice"):
                notice = _notice(project, index, event)
            text = ""
            if len(prompt.strip()) >= MIN_PROMPT_CHARS and (_proactive(delivery) or with_map):
                if with_map:
                    _refresh_quietly(project, index)
                edited = edited_files(project, event.get("session_id"))
                with step("build context"):
                    context = build_context(
                        project, index, prompt, with_map=with_map, edited=edited, guess_files=False, told=sent.told,
                        agent=agent, delivery=delivery,
                    )
                if not _proactive(delivery):
                    context.picked, context.overflow = [], []  # only the map, which the project turned on
                with step("claim"):
                    text = _claimed(context, sent, LIMIT - len(notice) - 100)
            advice = _route_quietly(project, index, prompt, event) if not event.get("agent_id") else ""
            if text or notice or advice:
                message = "\n\n".join(part for part in (CONTEXT_HEADER, notice, text) if part) if text or notice else ""
                if not _tell(stdout, "UserPromptSubmit", message, sent, advice):
                    return 0
        notice = ""
    except Exception:  # noqa: BLE001 - a hook must never break the session
        return 0
    finally:
        _clean_up(project if notice else None, sent)
    return 0


def _route_quietly(project: Project, index: Index, prompt: str, event: dict[str, Any]) -> str:
    """In shadow or advisory routing, what this prompt would need, worked out locally and recorded as counts. In
    advisory, also a line for the user. Off by default; any problem means no advice."""
    try:
        from .settings import _load, own_file

        mine = _load(own_file()).get("routing")
        if not isinstance(mine, dict) or mine.get("mode") not in ("shadow", "advisory") or len(prompt.strip()) < MIN_PROMPT_CHARS:
            return ""  # off, as it is unless you turned it on: nothing more is loaded
        from .complexity import assess_in
        from .routing import read_limits

        limits = read_limits(project=project)
        from .routing import record, recommend

        with step("routing"):
            edited = edited_files(project, event.get("session_id"))
            rec = recommend(assess_in(project, index, prompt, limits.protected, use_map=False, edited=edited), "claude", limits)
            record(project, rec, limits.mode)
        if limits.mode != "advisory":
            return ""
        if rec.keeps_selection:
            return f"Tiffin AI routing: {rec.complexity.tier} task; keep your model and effort."
        return f"Tiffin AI routing: {rec.complexity.tier} task; {rec.model} at {rec.effort_value} effort would likely do. Nothing was changed."
    except Exception:  # noqa: BLE001 - advice is never worth a broken prompt
        return ""


def _notice(project: Project, index: Index, event: dict[str, Any]) -> str:
    """What is wrong with the rule files, said once. Only to the main conversation: the user reads that, and
    not what a helper is told."""
    if event.get("agent_id"):
        return ""
    from .compile import for_agent, rule_notices

    return for_agent(rule_notices(project, index, NOTICE_LIMIT))


def _clean_up(unsaid: Project | None, sent: Sent | None) -> None:
    """After a hook: what didn't go out may go out next time. ``unsaid``: the project whose notice didn't."""
    if sent:
        sent.close()
    if unsaid:
        try:
            from .compile import forget_notices

            forget_notices(unsaid)
        except Exception:  # noqa: BLE001 - `tiffinai check` says it too
            pass


def helper_hook(stdin: TextIO = sys.stdin, stdout: TextIO = sys.stdout) -> int:
    """SubagentStart: give a helper what applies whatever its task is."""
    sent = None
    try:
        event = _read_event(stdin)
        project = Project.find(event.get("cwd") or None)
        if not project.has_rule_inputs or not event.get("agent_id") or not event.get("agent_type"):
            return 0
        from .compile import refresh_rules

        sent = _sent_to(project, event)
        if not _lacks_essentials(event, sent) or not _proactive(_delivery(project)):
            return 0
        with Index(project.db_path) as index:
            refresh_rules(project, index)
            if text := _essentials(project, index, sent):
                _tell(stdout, "SubagentStart", f"{CONTEXT_HEADER}\n\n{text}", sent)
    except Exception:  # noqa: BLE001 - likewise
        return 0
    finally:
        if sent:
            sent.close()
    return 0


def _lacks_essentials(event: dict[str, Any], sent: Sent) -> bool:
    """Whether this agent may be without core.md and the rules for the whole project: a helper, or anyone
    whose conversation was compacted. (The main conversation gets them with its first prompt.)"""
    if event.get("agent_id") and event.get("agent_type") in LEAN_HELPERS:
        return False
    return bool(event.get("agent_id") or sent.compacted)


def _essentials(project: Project, index: Index, sent: Sent, room: int = LIMIT - 100, delivery=None) -> str:
    from .route import essentials

    return _claimed(essentials(project, index, sent.told, "claude", delivery or _delivery(project)), sent, room)


def _delivery(project: Project):
    """How much guidance this project's hooks send by themselves (`tiffinai settings delivery`)."""
    from .route import DELIVERIES
    from .settings import delivery

    return DELIVERIES[delivery(project)]


def _proactive(delivery) -> bool:
    """Whether a delivery sends any guidance unasked: "enforcement-only" sends none, only what the checks find."""
    return delivery.core or delivery.prompt > 0


def _file_rules(chunks: list, rel: str, sent: Sent, room: int, delivery=None) -> str:
    """The rules for a file the agent has just opened or edited, if it hasn't had them yet. What doesn't
    fit in ``room`` characters, or in the delivery's budget, comes with the next file it applies to; with
    the legacy delivery also when this one is opened or edited again. Otherwise a file the agent has had
    its rules for brings nothing new, unless those rules changed. A helper, and the agent after its
    conversation was compacted, start again."""
    from .route import LEGACY, rules_for_file

    delivery = delivery or LEGACY
    matching = rules_for_file(chunks, rel, delivery)
    if not matching or delivery.file <= 0:
        return ""
    if not delivery.reopened:
        signature = "\n".join(f"{c.id}\0{c.render()}" for c in matching)
        if not sent.claim("opened " + rel, signature):
            return ""
    title = f"Project rules for `{rel}` and files like it:"
    lines, left = [], delivery.file
    room -= len(title) + 1
    for c in matching:
        name, text = "rule " + c.id, c.render()
        if len(text) > LIMIT // 2:
            name = "read hint for " + name
            text = f"{c.summary()} (too long to send: read {c.source})"
        line = f"- [{c.id}] {text}"
        cost = estimate_tokens(text)
        if len(line) < room and (cost <= left or not lines) and sent.claim(name, text):
            lines.append(line)
            left -= cost
            room -= len(line) + 1
    return "\n".join([title, *lines]) if lines else ""


@dataclass
class _Checked:
    """What the rules found in an edited file."""

    result: Any  # a CheckResult
    head: str = ""  # the commit it was compared with
    clean: bool = False  # the file is the same as in that commit


def _check_edit(project: Project, chunks: list, rel: str, rejected: list[str]) -> _Checked:
    """Check a file's lines that are new since the last commit. ``rejected``: rules that can't be read."""
    from .approval import Approvals
    from .changes import changes_since, whole_file
    from .chunk import Chunk
    from .checks import check

    head = ""
    changes = []
    if project.is_git:
        head = run_git(project.root, "rev-parse", "--verify", "--quiet", "HEAD").strip()
        changes = changes_since(project, "HEAD", [rel]) if head else []
    if not project.is_git or (all(c.aside for c in changes) and not run_git(project.root, "ls-files", "--", rel)):
        whole = whole_file(project, rel)  # nothing to compare with: all of it is new
        changes = [whole] if whole else []
    result = check(project, chunks, changes, Approvals(project).allows, scope="edit")
    clean = all(c.aside for c in changes)
    if not clean:
        # Nobody can say which files a broken rule is about, so no edit counts as fully checked until it is mended.
        result.unchecked += [Chunk(name, "", "", enforce={"kind": "unknown"}) for name in rejected]
    return _Checked(result, head, clean)


def _written(event: dict[str, Any]) -> set[str] | None:
    """The lines the agent's tool wrote, stripped: what Write, Edit and MultiEdit put in, and the lines
    Claude Code's patch of the edit adds. None if the event doesn't say, and then nothing in the file is
    known to be the agent's."""
    tool_input = event.get("tool_input") or {}
    texts = [tool_input.get(key) for key in ("content", "new_string")]
    edits = tool_input.get("edits")
    texts += [e.get("new_string") for e in edits if isinstance(e, dict)] if isinstance(edits, list) else []
    texts = [t for t in texts if isinstance(t, str)]
    patch = (event.get("tool_response") or {}).get("structuredPatch") if isinstance(event.get("tool_response"), dict) else None
    for hunk in patch if isinstance(patch, list) else []:
        lines = hunk.get("lines") if isinstance(hunk, dict) else None
        texts += [line[1:] for line in lines if isinstance(line, str) and line.startswith("+")] if isinstance(lines, list) else []
    if not texts:
        return None
    return {line.strip() for text in texts for line in text.splitlines() if line.strip()}


def _set_aside_earlier(project: Project, rel: str, result, event: dict[str, Any]) -> None:
    """Leave the agent what it wrote. A problem on a line of the file that the edit didn't write was there
    before it, perhaps the user's own unsaved work: it is said, but blocks nothing and asks for no fix."""
    written = _written(event)
    try:
        lines = (project.root / rel).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return
    mine = []
    for v in result.violations:
        if v.file == rel and v.line and 0 < v.line <= len(lines):
            if written is None or lines[v.line - 1].strip() not in written:
                result.elsewhere.append(v)
                continue
        mine.append(v)
    result.violations = mine


def _also_found(project: Project, result, sent: Sent, room: int) -> str:
    """What else the agent should know about its edit: commands that may not run, what rules on trial found,
    and old problems. Of the last, only those that fit in ``room`` characters are said, and count as said."""
    from .approval import fingerprint
    from .checks import ELSEWHERE

    parts = []
    if waiting := [c for c in result.waiting if sent.claim("waiting " + c.id, fingerprint(project, c))]:
        names = ", ".join(c.id for c in waiting)
        parts.append(f"Not checked: {names}. {UNALLOWED} Only they can, with `tiffinai approve` in a terminal.")
        room -= len(parts[-1]) + 2
    if trial := [v for v in result.violations if v.trial]:
        text = f"{TRIAL} Tell the user; it blocks nothing:\n" + "\n".join(f"- {v}" for v in trial)
        if len(text) > room:
            text = text[: max(0, room - 80)].rsplit("\n", 1)[0] + "\n(There is more: `tiffinai check` shows all of it.)"
        parts.append(text)
        room -= len(text) + 2
    title = f"{ELSEWHERE} They block nothing, so tell the user:"
    room -= len(title)
    old = []
    for v in result.elsewhere:
        problem = str(v)
        line = f"- {problem}"
        if len(line) < room and sent.claim("elsewhere " + problem, problem):
            old.append(line)
            room -= len(line) + 1
    if old:
        parts.append("\n".join([title, *old]))
    return "\n\n".join(parts)


def _count_quietly(project: Project, event: dict[str, Any], rel: str, checked: _Checked, chunks: list) -> None:
    """Add the edit to the numbers for `tiffinai rework`. Any problem with that is not the agent's."""
    try:
        from .settings import counting

        if counting():
            from .rework import record

            record(project, event, rel, checked.result, [c for c in chunks if c.enforced], checked.head, checked.clean)
    except Exception:  # noqa: BLE001 - numbers are never worth an interruption
        pass


def file_hook(stdin: TextIO = sys.stdin, stderr: TextIO = sys.stderr, stdout: TextIO = sys.stdout) -> int:
    """PostToolUse on reading or changing a file: send the rules for such files, once. After a change,
    also note the file for later maps and run the enforced rules on it; exit 2 to show violations."""
    sent = checked = None
    notice = ""
    try:
        event = _read_event(stdin)
        tool_input = event.get("tool_input") or {}
        file_path = tool_input.get("file_path") or tool_input.get("path")
        if not file_path:
            return 0
        with step("find project"):
            project = Project.find(event.get("cwd") or None)
        if not project.has_rule_inputs:
            return 0
        from .chunk import chunks_for
        from .compile import refresh_rules, rejected_rules

        rel = project.rel(str(file_path))
        changed = event.get("tool_name") != "Read"
        if changed:
            try:
                record_edit(project, event.get("session_id"), str(file_path))
            except Exception:  # noqa: BLE001 - the checks still matter if the note fails
                pass
        with step("session"):
            sent = _sent_to(project, event)
        with Index(project.db_path) as index:
            with step("refresh rules"):
                refresh_rules(project, index)
            chunks = chunks_for(index.all_chunks(), "claude")
            broken, parts, room = "", [], LIMIT
            rejected = rejected_rules(index)
            if changed and (rejected or any(c.enforced for c in chunks)):
                try:
                    with step("check edit"):
                        checked = _check_edit(project, chunks, rel, rejected)
                    _set_aside_earlier(project, rel, checked.result, event)
                    if checked.result.blocking:
                        broken = f"{BROKEN} Fix them before continuing:\n" + "\n".join(f"- {v}" for v in checked.result.blocking)
                        room -= len(broken) + 2
                    parts.append(_also_found(project, checked.result, sent, room))
                except Exception:  # noqa: BLE001 - the rules still go out if a check fails
                    sent.release()
            if room - sum(map(len, parts)) > NOTICE_LIMIT + 200:
                try:
                    notice = _notice(project, index, event)
                    parts.append(notice)
                except Exception:  # noqa: BLE001 - a notice must not suppress a violation
                    pass
            claimed = len(sent.claimed)
            try:
                with step("rules for file"):
                    parts.append(_rules_to_send(project, index, chunks, event, rel, sent, room - sum(map(len, parts)) - 4))
            except Exception:  # noqa: BLE001 - and a violation is still reported if the rules can't be read
                sent.release(claimed)
        parts = [part for part in parts if part]
        if broken:
            # With exit code 2, Claude sees only this stream.
            if not _deliver(stderr, "\n\n".join([broken, *parts]) + "\n", sent):
                return 0
        elif parts and not _tell(stdout, "PostToolUse", "\n\n".join(parts), sent):
            return 0
        notice = ""
        if checked and not PROFILING:  # a profile's runs aren't edits anyone made
            _count_quietly(project, event, rel, checked, chunks)
        return 2 if broken else 0
    except Exception:  # noqa: BLE001
        return 0
    finally:
        _clean_up(project if notice else None, sent)


def _rules_to_send(project: Project, index: Index, chunks: list, event: dict[str, Any], rel: str, sent: Sent, room: int) -> str:
    """What an agent should know about the file it works on, and the essentials if it may have lost them."""
    parts = []
    room -= len(CONTEXT_HEADER) + 4
    delivery = _delivery(project)
    if not _proactive(delivery):
        return ""
    if room > LIMIT // 2 and _lacks_essentials(event, sent) and (text := _essentials(project, index, sent, room, delivery)):
        parts.append(text)
        room -= len(text) + 2
    if any(c.paths and not c.enforced for c in chunks) and (text := _file_rules(chunks, rel, sent, room, delivery)):
        parts.append(text)
    return "\n\n".join([CONTEXT_HEADER, *parts]) if parts else ""


def _whose(plan, blocking: list, turn: set[str]) -> tuple[list, list]:
    """Split what the whole change lacks into what this turn's edits brought about, at the place they did,
    and what was there before them: the user's own work, an earlier turn's, or edits made through shell
    commands, which no hook sees. A rule counts as the turn's if the files it is about that the turn edited
    set it off by themselves."""
    from .checks import Violation, triggered

    rules = {c.id: c for c in plan.chunks}
    ours, before = [], []
    edited = [c for c in plan.changes if c.path in turn]
    for v in blocking:
        where = triggered(rules[v.rule_id], edited) if v.rule_id in rules and edited else None
        if where:
            ours.append(Violation(v.rule_id, v.message, where[0], where[1]))
        else:
            before.append(v)
    return ours, before


def _listed(found: list, why: dict[str, str]) -> list[str]:
    from .approval import visible

    lines = []
    for v in found:
        lines.append(f"- {visible(str(v))}")
        if why.get(v.rule_id):
            lines.append(f"  Why: {visible(why[v.rule_id].strip())}")
    return lines


def stop_hook(stdin: TextIO = sys.stdin, stderr: TextIO = sys.stderr, stdout: TextIO = sys.stdout) -> int:
    """Stop: check the work so far as one change against the rules about the change as a whole, which the
    edit hook leaves until then. Only what this turn's own edits lack keeps Claude working: exit 2, and it
    reads ``stderr``. What was missing before the turn is the user's to decide, so the user is told, once
    in a session, and Claude is asked to change nothing. A finding is said once in a turn, and never while
    Claude is already going on because of a stop hook: an agent that can't put it right must still be
    able to stop."""
    sent = None
    try:
        event = _read_event(stdin)
        if event.get("hook_event_name") != "Stop" or event.get("stop_hook_active") or event.get("permission_mode") == "plan":
            return 0
        with step("find project"):
            project = Project.find(event.get("cwd") or None)
        if not project.has_rule_inputs or not project.is_git:
            return 0
        from .chunk import WHOLE_KINDS
        from .contribution import make_plan, run_plan

        if not _any_rule(project, lambda c: c.enforced and c.kind in WHOLE_KINDS):
            return 0  # nothing to judge the change by: no need to ask git what changed
        turn, edited = turn_edits(project, event.get("session_id"))
        with step("contribution plan"):
            plan = make_plan(project)
        plan.chunks = [c for c in plan.chunks if c.enforced and c.kind in WHOLE_KINDS]
        if not plan.chunks or not plan.changes:
            return 0
        with step("run plan"):
            report = run_plan(plan, lambda _rule: False)
        if not report.result.blocking:
            return 0
        why = {c.id: c.why for c in plan.chunks}
        ours, before = _whose(plan, report.result.blocking, edited)
        sent = Sent(project, event.get("session_id"))
        if ours:
            lines = [MISSING, *_listed(ours, why)]
            if before:
                lines += ["", f"{EARLIER} Don't change that work; mention it to the user:", *_listed(before, why)]
            text = "\n".join(lines)[:LIMIT] + "\n"
            if not sent.claim(f"whole change, turn {turn}", text) or not _deliver(stderr, text, sent):
                return 0
            return 2
        text = "\n".join([f"Tiffin AI: {EARLIER} Claude was not asked to change it:", *_listed(before, why)])[:LIMIT]
        if sent.claim("whole change, before", text):
            _deliver(stdout, json.dumps({"systemMessage": text}), sent)
        return 0
    except Exception:  # noqa: BLE001 - never keep an agent from stopping because of a Tiffin AI problem
        return 0
    finally:
        if sent is not None:
            sent.close()


def _any_rule(project: Project, wanted, or_rejected: bool = False) -> bool:
    """Whether a rule the index holds is ``wanted``, or with ``or_rejected`` a rule file couldn't be read. The
    index has every rule the files have, so without one there, a contribution plan would find none."""
    from .compile import refresh_rules, rejected_rules

    with step("rules first"), Index(project.db_path) as index:
        refresh_rules(project, index)
        return any(wanted(c) for c in index.all_chunks()) or (or_rejected and bool(rejected_rules(index)))


def codex_stop_hook(stdin: TextIO = sys.stdin, stdout: TextIO = sys.stdout) -> int:
    """Show contribution findings at the end of a Codex turn, including shell edits."""
    try:
        event = _read_event(stdin)
        if event.get("hook_event_name") != "Stop" or event.get("stop_hook_active") or event.get("permission_mode") == "plan":
            return 0
        project = Project.find(event.get("cwd") or None)
        if not project.has_rule_inputs:
            return 0
        from .contribution import make_plan, permission, run_plan, to_text

        if not _any_rule(project, lambda c: c.enforced, or_rejected=True):
            return 0
        plan = make_plan(project)
        if not plan.enforced or not plan.changes:
            return 0
        report = run_plan(plan, permission(plan, allow_commands=False))
        if report.result.violations or report.not_checked:
            text = to_text(report)
            if len(text) > LIMIT:
                text = text[: LIMIT - 60].rpartition("\n")[0] + "\nSee all findings with `tiffinai check`."
            # The same findings at the end of every turn would only be noise: say them again when they change.
            sent = Sent(project, event.get("session_id"))
            try:
                if sent.claim("codex findings", text):
                    _deliver(stdout, json.dumps({"systemMessage": text}), sent)
            finally:
                sent.close()
    except Exception:  # noqa: BLE001 - never interrupt a Codex turn on failure
        return 0
    return 0
