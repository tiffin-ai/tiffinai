"""Sessions Tiffin AI starts itself, so that a model and effort can be chosen before the agent starts work.

Two ways, both on what Claude Code documents and what was checked against Claude Code 2.1.345:

- ``launch``: work out what the task needs, then start Claude Code as usual, interactive, with `--model` and
  `--effort`. Everything else is Claude Code's own: its screen, permissions, hooks, resume. The model is chosen
  once, for the session.
- ``Session``: one request at a time, each with the model it needs. The first starts a conversation (`claude -p`),
  the next ones go on with it (`--resume <id>`), so the agent keeps what was said. Checked: a resumed
  conversation can change model and still knows the earlier turns. A change costs: the new model can't use the
  old one's cache and reads the whole conversation again (checked: $0.25 at API prices for a two-line conversation,
  57,000 tokens of Claude Code's own instructions and tools, against $0.01 on the model it began with). So the model changes only when the task needs another tier.

Permissions stay Claude Code's: nothing here passes a permission mode, and in `-p` mode anything that would ask
is refused (`--permission-prompts none`) and reported. The cost shown is what Claude Code reports at API list
prices; on a subscription it is not what you pay. Billing is shown only as Claude Code reports it.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from typing import Callable, Iterable

from .project import your_environment
from .routing import AGENTS, MODEL_TIERS, NEEDS, Limits, Recommendation, recommend


@dataclass
class Turn:
    prompt: str
    requested_model: str | None
    requested_effort: str | None
    observed_model: str | None = None  # what the agent said it started with
    session_id: str | None = None
    text: str = ""
    tools: list[str] = field(default_factory=list)
    denied: list[str] = field(default_factory=list)
    cost: float | None = None  # USD at API list prices, as the agent reports it
    usage: dict = field(default_factory=dict)
    billing: str = "unknown"
    error: str = ""
    complexity: str = ""  # what routing made of the request
    model_tier: str | None = None  # the tier it ran on, None if the user's own choice
    verified: bool | None = None  # the user's check after it: None when there is none
    outcome: str = "unchecked"  # routing.OUTCOMES: why it failed, when it did
    escalated: bool = False  # this was a second try, one tier up
    api_calls: int = 0  # the model calls the agent made for it (its num_turns)

    @property
    def model_confirmed(self) -> bool:
        return bool(self.requested_model) and self.observed_model == self.requested_model


def claude_command(prompt: str, model: str | None, effort: str | None, resume: str | None, executable: str = "claude") -> list[str]:
    cmd = [executable, "-p", prompt, "--output-format", "stream-json", "--verbose", "--permission-prompts", "none"]
    if model:
        cmd += ["--model", model]
    if effort:
        cmd += ["--effort", effort]
    if resume:
        cmd += ["--resume", resume]
    return cmd


def read_events(lines: Iterable[str], turn: Turn, show: Callable[[str], None] = lambda _t: None) -> Turn:
    """Fill ``turn`` from Claude Code's stream-json events, showing the agent's words and tools as they come."""
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            turn.observed_model = event.get("model")
            turn.session_id = event.get("session_id") or turn.session_id
            source = event.get("apiKeySource")
            turn.billing = {"none": "your Claude login (no API key)"}.get(source, f"API key ({source})" if source else "unknown")
        elif kind == "assistant":
            for block in (event.get("message") or {}).get("content", []):
                if block.get("type") == "text" and block.get("text"):
                    show(block["text"])
                elif block.get("type") == "tool_use":
                    turn.tools.append(block.get("name", "?"))
                    show(f"[{block.get('name', '?')}]")
        elif kind == "result":
            turn.text = event.get("result") or ""
            turn.cost = event.get("total_cost_usd")
            turn.usage = event.get("usage") or {}
            turn.api_calls = int(event.get("num_turns") or 0)
            turn.session_id = event.get("session_id") or turn.session_id
            turn.denied = [d.get("tool_name", "?") for d in event.get("permission_denials") or [] if isinstance(d, dict)]
            if event.get("is_error"):
                turn.error = event.get("subtype") or "error"
    return turn


Runner = Callable[[list[str], str], Iterable[str]]


def run_process(cmd: list[str], cwd: str) -> Iterable[str]:
    """Run the agent and yield its output lines. Its input is closed: in -p mode it reads nothing more."""
    proc = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    try:
        assert proc.stdout is not None
        yield from proc.stdout
    finally:
        proc.wait()


@dataclass
class Session:
    """One conversation with Claude Code, each request with the model it needs."""

    cwd: str
    limits: Limits
    assess: Callable[[str], object]  # task -> complexity.Assessment
    run: Runner = run_process
    executable: str = "claude"
    automatic: bool = True  # False: keep the locked model and effort
    model: str | None = None  # the model in use, or locked
    effort: str | None = None
    session_id: str | None = None
    turns: list[Turn] = field(default_factory=list)
    escalated: set[int] = field(default_factory=set)
    verify: str | None = None  # the user's check, run after each request: tests, a build
    auto_escalate: bool = False  # after a failure that is the agent's, try once more one tier up
    project: object = None  # where outcomes are recorded; None: nowhere
    learned: dict = field(default_factory=dict)
    check: Callable[[str, str], tuple[int, str]] | None = None  # runs ``verify``: (exit code, output)
    home: object = None  # where spend is recorded (tests)

    def plan(self, prompt: str) -> tuple[Recommendation | None, str | None, str | None]:
        """The model and effort for this request: the recommendation within the limits. A move to a cheaper model
        is made only when it is likely to cost less than staying, counting the conversation it has to read again
        (``weigh_switch``); a move to a more capable one is made because the task needs it."""
        if not self.automatic:
            return None, self.model, self.effort
        rec = recommend(self.assess(prompt), "claude", self.limits, self.model, self.effort, self.learned)
        if rec.keeps_selection:
            return rec, self.model, self.effort
        if self.model and rec.model and rec.model != self.model:
            weighed = weigh_switch(self.model, rec.model, self.context_tokens(), rec.complexity.tier, self.return_chance())
            rec.notes.append(weighed.why)
            if not weighed.worth:
                return rec, self.model, self.effort
        return rec, rec.model, rec.effort_value

    def return_chance(self, recent: int = 4) -> float:
        """The share of the last few requests that needed the model in use or more: how likely the conversation is
        to come back to it after a switch down."""
        current = tier_of(self.model)
        if not current:
            return 0.0
        tiers = [NEEDS.get(t.complexity, (None, None))[0] for t in self.turns[-recent:] if t.complexity]
        needed = [t for t in tiers if t]
        return sum(MODEL_TIERS.index(t) >= MODEL_TIERS.index(current) for t in needed) / len(needed) if needed else 0.0

    def context_tokens(self) -> int:
        """About how long the conversation is, from the last request's usage: what each of its model calls read,
        on average. An estimate: the last call read the most."""
        if not self.turns:
            return 0
        u = self.turns[-1].usage or {}
        total = sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
        return total // max(1, self.turns[-1].api_calls)

    def ask(self, prompt: str, show: Callable[[str], None] = lambda _t: None, model: str | None = None, effort: str | None = None,
            escalated: bool = False) -> Turn:
        rec, chosen_model, chosen_effort = self.plan(prompt)
        model, effort = model or chosen_model, effort or chosen_effort
        before = self.spent()
        turn = Turn(prompt, model, effort, session_id=self.session_id, escalated=escalated)
        if escalated and self.turns:
            turn.complexity = self.turns[-1].complexity  # the request it tries again
        else:
            turn.complexity = (rec.complexity if rec else self.assess(prompt)).tier
        turn.model_tier = tier_of(model)
        try:
            read_events(self.run(claude_command(prompt, model, effort, self.session_id, self.executable), self.cwd), turn, show)
        except OSError as error:
            turn.error = f"could not start {self.executable}: {error}"
        if turn.session_id:
            self.session_id = turn.session_id
        if not turn.error:
            self.model, self.effort = turn.observed_model or model, effort
        self.turns.append(turn)
        self._judge(turn)
        self._remember(turn, self.spent() - before)
        if self.auto_escalate and turn.outcome == "agent" and not escalated:
            show("Tiffin AI: the check failed; trying once more, one tier up.")
            self.escalate(show)
        return turn

    def _judge(self, turn: Turn) -> None:
        """Run the user's check, and say whose failure a failure is."""
        if turn.error:
            turn.outcome = classify(turn, None, "")
            return
        if not self.verify:
            return
        run = self.check or run_check
        code, output = run(self.verify, self.cwd)
        if code != 0 and not looks_environmental(code, output):
            again, again_output = run(self.verify, self.cwd)  # a flaky test passes the second time
            if again == 0:
                turn.verified, turn.outcome = True, "flaky"
                return
            output = again_output
        turn.verified = code == 0
        turn.outcome = classify(turn, code, output)

    def _remember(self, turn: Turn, cost: float) -> None:
        try:
            from .routing import add_spend, record_outcome

            add_spend(cost, self.home)
            if self.project is not None and turn.complexity:
                record_outcome(self.project, turn.complexity, turn.model_tier, turn.outcome, turn.escalated, cost)
        except Exception:  # noqa: BLE001 - numbers are never worth a broken session
            pass

    def escalate(self, show: Callable[[str], None] = lambda _t: None) -> Turn | None:
        """Ask the last request again one model tier up, within the ceiling. Once per request; the work it did
        stays, and the agent is told it is a second try."""
        if not self.turns or len(self.turns) - 1 in self.escalated:
            return None
        last = self.turns[-1]
        spec = AGENTS["claude"]
        current = next((tier for tier, name in spec.models.items() if name == (last.observed_model or last.requested_model)), "standard")
        ceiling = MODEL_TIERS.index(self.limits.max_model)
        up = MODEL_TIERS.index(current) + 1
        if up > ceiling:
            return None
        self.escalated.add(len(self.turns) - 1)
        again = "The last attempt did not finish the request. Look at what is already done, then complete it:\n\n" + last.prompt
        return self.ask(again, show, model=spec.models[MODEL_TIERS[up]], effort=last.requested_effort, escalated=True)

    def spent(self) -> float:
        """What the conversation cost so far at API list prices. A resumed conversation reports its total so far
        (checked: the second turn's figure holds the first's), so each conversation counts once, at its latest."""
        latest: dict[str, float] = {}
        for t in self.turns:
            if t.cost is not None:
                latest[t.session_id or f"turn {id(t)}"] = t.cost
        return sum(latest.values())


# About what a request of each size writes, to weigh a switch. A rough guess, not measured per project.
OUTPUT_GUESS = {"trivial": 1_000, "simple": 3_000, "standard": 8_000, "complex": 20_000}
MIN_SAVING = 0.01  # USD: a smaller saving is not worth leaving a warm conversation


@dataclass
class Switch:
    worth: bool
    stay: float | None  # USD at list prices for this request on the current model
    move: float | None  # the same on the proposed model, with the conversation read into its cache again
    why: str


def weigh_switch(current: str, proposed: str, context: int, complexity: str, return_chance: float = 0.0) -> Switch:
    """Whether moving this conversation to ``proposed`` is likely to cost less than staying on ``current``. A switch
    makes the new model read the whole conversation into its cache (a cache write); staying reads it from cache.
    Only this request is counted, so a cheaper model has to pay for itself at once, and ``return_chance`` (how likely
    the next requests need ``current`` again, from the recent ones) adds what coming back would cost: the
    conversation written into ``current``'s cache again. Going up is never refused here, since that is about what
    the task needs. Unknown prices: stay, unless going up."""
    from .prices import PRICES

    a, b = tier_of(current), tier_of(proposed)
    up = MODEL_TIERS.index(b) > MODEL_TIERS.index(a) if a and b else (
        current in PRICES and proposed in PRICES and PRICES[proposed].out > PRICES[current].out)
    if up:
        return Switch(True, None, None, f"Moving up to {proposed}: the task needs more than {current}.")
    if current not in PRICES or proposed not in PRICES:
        return Switch(False, None, None, f"Staying on {current}: its price or {proposed}'s isn't known, so a switch can't be weighed.")
    out = OUTPUT_GUESS.get(complexity, 8_000)
    now, new = PRICES[current], PRICES[proposed]
    stay = (context * now.read + out * now.out) / 1e6
    back = return_chance * (context + out) * (now.write_5m - now.read) / 1e6
    move = (context * new.write_5m + out * new.out) / 1e6 + back
    if context == 0 or stay - move >= MIN_SAVING:
        return Switch(True, stay, move, f"Switching to {proposed}: about ${move:.3f} against ${stay:.3f} staying on {current}"
                      f" ({context:,} tokens of conversation to read again).")
    because = f"{proposed} would read the {context:,}-token conversation again"
    if back:
        because += f", and the next requests will likely need {current} again"
    return Switch(False, stay, move, f"Staying on {current}: switching would cost about ${move:.3f} against ${stay:.3f}, because {because}.")


ENVIRONMENTAL = (
    "command not found", "is not recognized as an internal or external command", "no module named", "modulenotfounderror",
    "cannot find module", "enoent", "no such file or directory", "connection refused", "could not resolve host",
)
PROVIDER = ("rate limit", "rate_limit", "overloaded", "authentication", "unauthorized", "quota", "billing")


def looks_environmental(code: int | None, output: str) -> bool:
    """A check that couldn't run, rather than one the work failed: a tool or a package missing, a network down."""
    low = output.lower()
    return code in (126, 127) or any(text in low for text in ENVIRONMENTAL)


def classify(turn: Turn, code: int | None, output: str) -> str:
    """Whose failure it is. Only "agent" is worth a more capable model; the rest would fail on any model."""
    if turn.error:
        low = turn.error.lower()
        if "cancel" in low:
            return "cancelled"
        if any(text in low for text in PROVIDER) or low.startswith("could not start"):
            return "provider"
        return "agent"  # it ran out of turns, or stopped on an error of its own
    if code is None:
        return "unchecked"
    if code == 0:
        return "passed"
    if looks_environmental(code, output):
        return "environment"
    if turn.denied:
        return "permission"  # it was refused something it needed: the user's call, not a better model's
    return "agent"


def run_check(command: str, cwd: str) -> tuple[int, str]:
    """The user's own check, as they typed it, in the project. Never the agent's or the repository's."""
    try:
        done = subprocess.run(command, shell=True, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20 * 60,
                              env=your_environment())
    except subprocess.TimeoutExpired:
        return 124, "the check took longer than 20 minutes"
    return done.returncode, (done.stdout + done.stderr)[-4000:]


def tier_of(model: str | None) -> str | None:
    return next((tier for tier, name in AGENTS["claude"].models.items() if name == model), None)


def launch_command(model: str | None, effort: str | None, task: str, executable: str = "claude", agent: str = "claude") -> list[str]:
    """The agent's own interactive start with a model and effort, from the options its --help lists (checked:
    claude 2.1.345, codex 0.179.0, copilot 1.0.129, opencode 1.19.6)."""
    cmd = [executable]
    if agent == "codex":
        cmd += (["-m", model] if model else []) + (["-c", f"model_reasoning_effort={effort}"] if effort else []) + ([task] if task else [])
    elif agent == "copilot":
        # Copilot's default model is "auto", which refuses an effort (checked, 1.0.129): an effort needs a named model.
        cmd += (["--model", model, *(["--reasoning-effort", effort] if effort else [])] if model else []) + (["-i", task] if task else [])
    elif agent == "opencode":
        cmd += (["-m", model] if model else []) + (["--prompt", task] if task else [])  # it takes no effort at start
    else:
        cmd += (["--model", model] if model else []) + (["--effort", effort] if effort else []) + ([task] if task else [])
    return cmd
