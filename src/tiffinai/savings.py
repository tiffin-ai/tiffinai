"""`tiffinai labs savings`: where did the money for your coding agent go, and would other settings have cost less?

It reads the transcripts Claude Code and Codex keep on this computer, request by request. For Claude
Code it also replays them with the conversation compacted at another size (Codex never waits longer than
its own default, so there is nothing to win back there). Nothing is sent anywhere, and nothing is added
to the agent's context.

What a replay can and can't know:
- The requests, their sizes, cache use and prices are real. What you spent is the yardstick, never a
  second simulation.
- What follows a compaction is learned from your own compactions: how big the context is right after,
  and how much faster it then grows. With too few of them there is no estimate.
- Claude would not have taken the very same steps, and nothing here can see whether the work was as
  good. So a change is only recommended when the whole range, a much worse recovery, and the numbers
  without any one session all still show a saving, and only towards "auto", never below it.
"""

from __future__ import annotations

import json
import os
import random
from collections import defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path
from statistics import median

from .prices import CHECKED, CODEX_PRICES, HEADROOM, PRICES, Price, auto_window, known_model, label, price_of
from .report import ClaudeFolder, _local_day, _plain, _text_size, _typed_prompt
from .text import estimate_tokens

AROUND = 25  # requests looked at on each side of a compaction
MIN_COMPACTIONS, MIN_SESSIONS = 5, 3  # fewer than this is not enough to learn recovery from
DRAWS = 300
SMALLER = (250_000, 200_000)  # windows below "auto" that are tried too


# --- what the transcripts say ---------------------------------------------------------------------


@dataclass
class Compaction:
    auto: bool
    summary: int = 0  # tokens in the summary Claude wrote; that request is not in the transcript


@dataclass
class Step:
    """One request to the model."""

    model: str
    fresh: int = 0
    write_5m: int = 0
    write_1h: int = 0
    read: int = 0
    out: int = 0
    fast: bool = False
    us_only: bool = False
    day: str = ""
    compacted: Compaction | None = None  # Claude Code compacted right before this request
    counted: bool = True  # False: before the period asked for, or a copy
    copied: bool = False  # already read in another session: a fork starts with a copy of the original
    id: str = ""

    @property
    def new(self) -> int:
        return self.fresh + self.write_5m + self.write_1h

    @property
    def prompt(self) -> int:
        return self.new + self.read

    def price(self, prompt_tokens: float | None = None) -> Price:
        return price_of(self.model, self.prompt if prompt_tokens is None else prompt_tokens, self.fast, self.us_only)

    def new_price(self, price: Price) -> float:
        """What this request paid per token for input that was not read from the cache."""
        if not self.new:
            return price.write_1h
        return (self.fresh * price.fresh + self.write_5m * price.write_5m + self.write_1h * price.write_1h) / self.new

    def cost(self, model: str | None = None) -> float:
        p = price_of(model or self.model, self.prompt, self.fast, self.us_only)
        return (self.new * self.new_price(p) + self.read * p.read + self.out * p.out) / 1e6

    def without(self, tokens: int) -> Step:
        """The same request with this many fewer tokens at the start, which is what the cache holds first."""
        cached = min(tokens, self.read)
        left = 1 - min(tokens - cached, self.new) / self.new if self.new else 0.0
        return replace(
            self, read=self.read - cached, fresh=self.fresh * left, write_5m=self.write_5m * left, write_1h=self.write_1h * left
        )


@dataclass
class Stream:
    """One conversation with the model: a session, or one of its subagents."""

    session: str  # a fork carries the name of the session it was copied from: they are not separate evidence
    project: str
    steps: list[Step]
    prompts: dict[str, int] = field(default_factory=dict)  # day -> prompts you typed
    subagent: bool = False


@dataclass
class Ledger:
    streams: list[Stream] = field(default_factory=list)
    unknown: dict[str, int] = field(default_factory=lambda: defaultdict(int))  # model not in the price list -> requests

    def sessions(self) -> dict[str, list[Stream]]:
        out: dict[str, list[Stream]] = defaultdict(list)
        for s in self.streams:
            out[s.session].append(s)
        return out

    def steps(self) -> list[Step]:
        return [x for s in self.streams for x in s.steps if x.counted]


def read_ledger(folders: list[ClaudeFolder], since: str = "") -> Ledger:
    """Every request in these folders' transcripts, each counted once (a resumed or forked session
    starts with a copy of the old one)."""
    ledger = Ledger()
    seen: dict[str, str] = {}  # request or prompt -> the session it was first read in
    roots: dict[str, str] = {}  # session -> the one it was forked from
    for folder in folders:
        paths = [(p, False) for p in folder.path.glob("*.jsonl")]
        paths += [(p, True) for p in folder.path.glob("*/subagents/*.jsonl")]
        for path, subagent in sorted(paths, key=lambda x: (x[1], x[0].stat().st_mtime, x[0].name)):
            session = path.parent.parent.name if subagent else path.stem
            stream = _read_stream(path, roots.get(session, session), seen, ledger.unknown, since)
            stream.project, stream.subagent = str(folder.started_in), subagent
            roots[session] = stream.session
            if any(s.counted for s in stream.steps):
                ledger.streams.append(stream)
    return ledger


def _read_stream(path: Path, session: str, seen: dict[str, str], unknown: dict[str, int], since: str) -> Stream:
    stream = Stream(session, "", [])
    by_id: dict[str, Step] = {}
    pending: Compaction | None = None
    with path.open(encoding="utf-8", errors="replace") as lines:
        for raw in lines:
            try:
                entry = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(entry, dict):
                continue
            day = _local_day(entry.get("timestamp"))
            message = entry.get("message") if isinstance(entry.get("message"), dict) else {}
            if entry.get("subtype") == "compact_boundary":
                meta = entry.get("compactMetadata")
                pending = Compaction(auto=not isinstance(meta, dict) or meta.get("trigger") != "manual")
            elif entry.get("isCompactSummary"):
                if pending:
                    pending.summary = estimate_tokens(_text_size(message.get("content")))
            elif entry.get("type") == "user":
                uuid = str(entry.get("uuid") or "")
                has_result = isinstance(message.get("content"), list) and any(
                    isinstance(b, dict) and b.get("type") == "tool_result" for b in message["content"]
                )
                if uuid not in seen and day >= since and not has_result and _typed_prompt(entry, message.get("content")):
                    stream.prompts[day] = stream.prompts.get(day, 0) + 1
                    if uuid:
                        seen[uuid] = stream.session
            elif entry.get("type") == "assistant" and isinstance(message.get("usage"), dict):
                usage, msg_id = message["usage"], str(message.get("id") or entry.get("uuid"))
                model = known_model(str(message.get("model") or ""))
                if msg_id not in by_id:
                    if not any(usage.get(k) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")):
                        continue  # Claude Code's own notes, like "usage limit reached"
                    copied = msg_id in seen
                    if copied:
                        stream.session = seen[msg_id]
                    seen.setdefault(msg_id, stream.session)
                    if not model:
                        pending = None  # what followed the compaction can't be told from a request left out
                        unknown[str(message.get("model"))] += not copied and day >= since
                        continue
                    by_id[msg_id] = Step(model, day=day, compacted=pending, counted=not copied and day >= since, copied=copied, id=msg_id)
                    stream.steps.append(by_id[msg_id])
                    pending = None
                _fill(by_id[msg_id], usage)  # a streamed answer repeats its usage: the last one is final
    return stream


def _fill(step: Step, usage: dict) -> None:
    split = usage.get("cache_creation") if isinstance(usage.get("cache_creation"), dict) else {}
    written = int(usage.get("cache_creation_input_tokens") or 0)
    step.fresh = int(usage.get("input_tokens") or 0)
    step.read = int(usage.get("cache_read_input_tokens") or 0)
    step.out = int(usage.get("output_tokens") or 0)
    step.write_1h = min(written, int(split.get("ephemeral_1h_input_tokens") or 0))
    step.write_5m = written - step.write_1h
    step.fast, step.us_only = usage.get("speed") == "fast", usage.get("inference_geo") == "us"


# --- what a compaction does, learned from yours ---------------------------------------------------


@dataclass(frozen=True)
class Recovery:
    carried: float  # context right after a compaction, on top of what the session started with
    written: float  # share of that context that had to be written to the cache
    extra: float  # how much more the context then grew over AROUND requests than it did before
    summary: float  # tokens in the summary
    events: int = 0
    sessions: int = 0

    @property
    def enough(self) -> bool:
        return self.events >= MIN_COMPACTIONS and self.sessions >= MIN_SESSIONS

    def far_worse(self) -> list[Recovery]:
        """More left in the context, more growth after it, and both. All three, because a worse recovery
        can look better by moving the next compaction to a cheaper moment."""
        more = {"carried": 2 * self.carried, "summary": 2 * self.summary}
        growth = {"extra": max(3 * self.extra, 20_000.0)}
        return [replace(self, **more), replace(self, **growth), replace(self, **more, **growth)]


NONE = Recovery(0, 0, 0, 0)


Seen = tuple[float, int, int, int, int]  # carried, new tokens, all tokens, extra growth, summary


def compactions_seen(streams: list[Stream], models: set[str] | None = None) -> dict[str, list[Seen]]:
    """Session -> its compactions with AROUND undisturbed requests on each side, on these models. A
    compaction that forks share is one, read where most followed it, whichever file was read first."""
    best: dict[object, tuple[int, str, Seen]] = {}
    for stream in streams:
        steps = stream.steps
        for k, s in enumerate(steps):
            if not s.compacted or k < AROUND or k + AROUND > len(steps) or (models and s.model not in models):
                continue
            if any(x.compacted for x in steps[k - AROUND + 1 : k] + steps[k + 1 : k + AROUND]):
                continue
            grew_after = steps[k + AROUND - 1].prompt - s.prompt
            grew_before = steps[k - 1].prompt - steps[k - AROUND].prompt
            seen = (max(0, s.prompt - steps[0].prompt), s.new, s.prompt, grew_after - grew_before, s.compacted.summary)
            key = s.id or (id(stream), k)
            best[key] = max(best.get(key, (0, "", seen)), (len(steps) - k, stream.session, seen))
    out: dict[str, list[Seen]] = defaultdict(list)
    for _, session, seen in best.values():
        out[session].append(seen)
    return out


def average(by_session: dict[str, list[Seen]], drawn: list[str] | None = None) -> Recovery | None:
    """What these compactions had in common. A session drawn twice counts twice."""
    names = [g for g in (by_session if drawn is None else drawn) if by_session.get(g)]
    rows = [row for g in names for row in by_session[g]]
    if not rows:
        return None
    n, total = len(rows), [sum(r[i] for r in rows) for i in range(5)]
    return Recovery(total[0] / n, total[1] / max(1, total[2]), max(0.0, total[3] / n), total[4] / n, n, len(set(names)))


def learn_recovery(streams: list[Stream], models: set[str] | None = None) -> Recovery | None:
    return average(compactions_seen(streams, models))


# --- the replay -----------------------------------------------------------------------------------


def summary_cost(step: Step, context: float, cold: float, tokens: float) -> float:
    """The request that writes a summary: it reads the whole context (``cold`` of it no longer cached)."""
    p = step.price(context)
    return (context * (cold * step.new_price(p) + (1 - cold) * p.read) + tokens * p.out) / 1e6


def real_costs(steps: list[Step]) -> list[float]:
    """What each request did cost, with the summary written before it."""
    return [
        s.cost() + (summary_cost(s, steps[k - 1].prompt, 0, s.compacted.summary) if k and s.compacted else 0.0)
        for k, s in enumerate(steps)
    ]


def replay(steps: list[Step], limits: dict[str, float], recovery: Recovery) -> tuple[float, int]:
    """What these requests would have cost if Claude Code had compacted at ``limits[model]`` tokens, and
    how many compactions that adds. With no limits it is what they did cost, to the cent, plus the
    summary requests, which transcripts leave out.

    Your own compactions stay for as long as nothing has changed. After an added one, the automatic ones
    that followed would not have happened: they are dropped, and so is the extra growth they caused,
    because the added one brings its own.
    """
    cost, added = 0.0, 0
    context = real = 0.0  # tokens in the context: in this replay, and as it really was
    changed = False  # this replay's context has left the real one
    owed = undo = 0.0  # growth still to add after an added compaction, or to take out after a dropped one
    undo_for = 0  # requests left in which the dropped one's extra growth can still show up
    for k, s in enumerate(steps):
        if k == 0:
            spent, context = s.cost(), s.prompt
        elif s.compacted and (not changed or not s.compacted.auto):
            spent = s.cost() + summary_cost(s, context, 0, s.compacted.summary)
            context, changed, owed, undo = s.prompt, False, 0.0, 0.0
        else:
            if s.compacted:  # dropped. What this request added to the context can't be told from the summary
                growth, paid, cold, undo, undo_for = 0.0, 0.0, 0.0, recovery.extra, AROUND
            elif s.prompt >= real:
                growth = s.prompt - real
                paid = min(1.0, s.new / growth) if growth else 0.0
                cold = min(1.0, max(0.0, s.new - growth) / real) if real else 0.0
            else:  # something was cleared: the same share of a smaller or larger context goes
                context *= s.prompt / real
                growth, paid, cold = 0.0, 0.0, min(1.0, s.new / s.prompt)
            if changed:
                taken = min(growth, undo) if undo_for else 0.0
                undo_for = max(0, undo_for - 1)
                given = min(owed, recovery.extra / AROUND)
                growth, undo, owed = growth - taken + given, undo - taken, owed - given
                paid = paid or (1.0 if given else 0.0)
            limit = limits.get(s.model)
            after = min(steps[0].prompt + recovery.carried, context)
            if limit and context + growth >= limit and after < 0.9 * limit:
                spent = summary_cost(s, context, cold, recovery.summary)
                context, changed, owed, undo = after + growth, True, recovery.extra, 0.0
                added += 1
                p = s.price(context)
                new = after * recovery.written + growth * paid
            elif not changed:
                spent, context = s.cost(), s.prompt
                new = None
            else:
                spent = 0.0
                new = context * cold + growth * paid
                context += growth
                p = s.price(context)
            if new is not None:
                spent += (new * s.new_price(p) + (context - new) * p.read + s.out * p.out) / 1e6
        real = s.prompt
        if s.counted:
            cost += spent
    return cost, added


# --- what another window would have saved ---------------------------------------------------------


@dataclass
class Estimate:
    """The same work, with Claude Code compacting at ``window``. Shares are of everything you spent."""

    window: int
    saved: float | None = None  # dollars; None when there is too little to learn recovery from
    share: float = 0.0
    low: float | None = None  # 95% range of the share, from drawing your sessions again. None: one of
    high: float | None = None  # the two checks below already failed, so it was not worked out
    if_worse: float = 0.0  # if recovery is far worse than yours ever was
    without_one: float = 0.0  # the lowest share with any one session left out
    added: int = 0
    over: int = 0  # requests that were bigger than this window allows
    recovery: Recovery | None = None  # learned from compactions on the models it is about, and no others

    @property
    def safe(self) -> bool:
        return self.low is not None and min(self.low, self.if_worse, self.without_one) > 0

def estimate(ledger: Ledger, windows: dict[str, int], draws: int = DRAWS) -> Estimate:
    """``windows``: model -> the window to try on it. Other models stay as they were."""
    limits = {m: w - HEADROOM for m, w in windows.items()}
    groups = ledger.sessions()
    actual = {g: sum(replay(s.steps, {}, NONE)[0] for s in streams) for g, streams in groups.items()}
    # A session that never reached the limit comes out the same: no need to replay it every time.
    touched = [
        g for g, streams in groups.items()
        if any(x.prompt >= limits.get(x.model, float("inf")) for s in streams for x in s.steps)
    ]

    def saved(recovery: Recovery) -> dict[str, tuple[float, int]]:
        out = {}
        for g in touched:
            results = [replay(s.steps, limits, recovery) for s in groups[g]]
            out[g] = actual[g] - sum(r[0] for r in results), sum(r[1] for r in results)
        return out

    def share(of: dict[str, tuple[float, int]], drawn: list[str]) -> float:
        total = sum(actual[g] for g in drawn)
        return sum(of[g][0] for g in drawn if g in of) / total if total else 0.0

    everything = list(groups)
    result = Estimate(max(windows.values(), default=0))
    result.over = sum(s.counted and s.prompt >= limits.get(s.model, float("inf")) for g in touched for x in groups[g] for s in x.steps)
    seen = compactions_seen(ledger.streams, set(windows))
    recovery = result.recovery = average(seen)
    if not recovery or not recovery.enough or not touched:
        return result
    mine = saved(recovery)
    result.saved, result.added = sum(d for d, _ in mine.values()), sum(n for _, n in mine.values())
    result.share = share(mine, everything)
    result.if_worse = min(share(saved(worse), everything) for worse in recovery.far_worse())
    left = []
    for g in everything:
        if g not in mine and g not in seen:
            continue  # it adds nothing to the saving or to what is known about recovery
        rest = [x for x in everything if x != g]
        again = average(seen, rest)
        left.append(share(saved(again), rest) if again else 0.0)
    result.without_one = min(left, default=0.0)
    if min(result.if_worse, result.without_one) <= 0:
        return result
    dice, shares = random.Random(1), []
    for _ in range(draws):
        drawn = dice.choices(everything, k=len(everything))
        again = average(seen, drawn)
        if again:
            shares.append(share(saved(again), drawn))
    shares.sort()
    if shares:
        result.low, result.high = shares[int(0.025 * len(shares))], shares[min(len(shares) - 1, int(0.975 * len(shares)))]
    return result


# --- your settings --------------------------------------------------------------------------------

FULL_WINDOW = 1_000_000


def _window(value: object) -> int | None:
    """Tokens in a window setting (400000, "500k", "1M"), or None for "auto" and anything unreadable."""
    text = str(value).strip().lower()
    scale = {"k": 1_000, "m": 1_000_000}.get(text[-1:], 1)
    try:
        tokens = int(float(text.rstrip("km")) * scale)
    except (ValueError, OverflowError):
        return None
    return min(FULL_WINDOW, max(100_000, tokens)) if tokens > 0 else None


def windows_set(home: Path | None = None, env: dict[str, str] | None = None) -> dict[str, int]:
    """Model -> the auto-compact window you set for it, from the environment or your user settings.
    Models on "auto" are left out. Project and managed settings are not read."""
    everywhere = _window((os.environ if env is None else env).get("CLAUDE_CODE_AUTO_COMPACT_WINDOW", ""))
    if everywhere:
        return {m: everywhere for m in PRICES}
    try:
        settings = json.loads(((home or Path.home()) / ".claude" / "settings.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    if not isinstance(settings, dict):
        return {}
    out = {m: w for m in PRICES if (w := _window(settings.get("autoCompactWindow")))}
    per_model = settings.get("modelSettings")
    for name, own in per_model.items() if isinstance(per_model, dict) else []:
        model = known_model(str(name))
        if model and isinstance(own, dict) and "autoCompactWindow" in own:
            out.pop(model, None)
            if w := _window(own["autoCompactWindow"]):
                out[model] = w
    return out


# --- did it work? ---------------------------------------------------------------------------------

MIN_PROMPTS = 30  # typed prompts needed on each side of a change to compare them
MIX_SHIFT = 0.3  # share of the cost that moved to other projects or models: above this, not comparable


@dataclass
class Period:
    prompts: int = 0
    requests: int = 0
    cost: float = 0.0
    context: float = 0.0  # tokens, per request
    mix: dict[str, float] = field(default_factory=dict)  # project and model -> share of the cost


def period(ledger: Ledger, after: str = "", before: str = "9999") -> Period:
    """The work on the days between these two, neither included."""
    out, mix = Period(), defaultdict(float)
    for stream in ledger.streams:
        out.prompts += sum(n for day, n in stream.prompts.items() if after < day < before)
        for s, cost in zip(stream.steps, real_costs(stream.steps)):
            if s.counted and after < s.day < before:
                out.requests, out.cost, out.context = out.requests + 1, out.cost + cost, out.context + s.prompt
                mix[f"{stream.project} {s.model}"] += cost
    out.context /= max(1, out.requests)
    out.mix = {k: v / out.cost for k, v in mix.items()} if out.cost else {}
    return out


@dataclass
class Change:
    """Your window setting changed between two runs of this command."""

    seen: str  # the first run that saw the new setting
    was: dict[str, int]
    now: dict[str, int]
    forecast: dict | None  # what the last run before it said about this very change, untouched since
    before: Period
    after: Period
    assumed: bool = False  # ``before`` is from before the first run, so its setting was never seen

    @property
    def problem(self) -> str:
        if min(self.before.prompts, self.after.prompts) < MIN_PROMPTS:
            return (
                f"Too early to say: {self.before.prompts} prompts before and {self.after.prompts} after. "
                f"It takes {MIN_PROMPTS} on each side."
            )
        keys = set(self.before.mix) | set(self.after.mix)
        moved = sum(abs(self.before.mix.get(k, 0) - self.after.mix.get(k, 0)) for k in keys) / 2
        if moved > MIX_SHIFT:
            return f"Inconclusive: {moved:.0%} of the cost moved to other projects or models, so the two periods are different work."
        return ""


def load_runs(path: Path) -> list[dict]:
    """One entry per setting this command has seen: the days it first and last saw it, and the forecast."""
    try:
        runs = json.loads(path.read_text(encoding="utf-8"))["runs"]
        ok = [
            r for r in runs
            if isinstance(r["windows"], dict) and isinstance(r["first"], str) and isinstance(r["last"], str)
        ]
        return ok if isinstance(runs, list) else []
    except (OSError, ValueError, KeyError, TypeError):
        return []


def note_run(runs: list[dict], today: str, windows: dict[str, int], forecast: dict | None) -> list[dict]:
    """Remember today's setting. A forecast is kept as first made: it can't be improved after the fact."""
    if runs and runs[-1]["windows"] == windows:
        last = {**runs[-1], "last": today}
        if not last.get("forecast"):
            last["forecast"] = forecast
        return [*runs[:-1], last]
    return [*runs, {"first": today, "last": today, "windows": windows, "forecast": forecast}]


def _came_true(forecast: object, was: dict[str, int], now: dict[str, int]) -> bool:
    """Whether the change made is the one the forecast was about: those models to auto, and no other you use."""
    if not isinstance(forecast, dict) or not {"models", "used", "share", "low", "high"} <= set(forecast):
        return False
    changed, meant = {m for m in PRICES if was.get(m) != now.get(m)}, set(forecast["models"])
    return meant <= changed and not meant & set(now) and not (changed - meant) & set(forecast["used"])


def last_change(runs: list[dict], ledger: Ledger) -> Change | None:
    """The newest change of setting, with the work before and after it. The setting changed some time
    between two runs, so the days from the one to the other count for neither. Nor does anything before
    the old setting was first seen, unless nothing at all is known about that time."""
    if len(runs) < 2:
        return None
    old, new = runs[-2], runs[-1]
    first = len(runs) == 2
    forecast = old.get("forecast")
    return Change(
        new["first"], old["windows"], new["windows"], forecast if _came_true(forecast, old["windows"], new["windows"]) else None,
        period(ledger, after="" if first else old["first"], before=old["last"]), period(ledger, after=new["first"]), first,
    )


# --- the report -----------------------------------------------------------------------------------

CLAUDE, CODEX = "Claude Code", "Codex"
START = 10_000  # tokens: the unit the startup cost is given in
# The next cheaper current model. Older models with another tokenizer are left out: their token counts don't carry over.
CHEAPER = {
    "claude-fable-5-2": "claude-opus-5-5", "claude-fable-5-1": "claude-opus-5-5", "claude-fable-5": "claude-opus-5-5",
    "claude-opus-5-5": "claude-sonnet-5-5", "claude-opus-5": "claude-opus-5-5", "claude-opus-4-8": "claude-opus-5-5",
    "claude-opus-4-7": "claude-opus-5-5",
    "gpt-6.3-astra": "gpt-6.2-sol", "gpt-6.2-astra": "gpt-6.2-sol", "gpt-6-astra": "gpt-6.3-astra",
    "gpt-6.2-sol": "gpt-6.1-terra", "gpt-6.1-sol": "gpt-6.1-terra", "gpt-5.6-sol": "gpt-5.6-terra",
}


@dataclass
class Savings:
    since: str
    requests: int
    sessions: int
    cost: float
    by_model: dict[str, float]
    unknown: dict[str, int]
    windows: dict[str, int]
    to_auto: Estimate | None  # for the models you gave a bigger window than "auto"
    smaller: list[Estimate]  # windows below "auto"
    start: float  # tokens in a session's first request, median
    start_cost: float  # dollars that START fewer tokens there would have saved
    cheaper: tuple[str, str, float, float] | None  # model, other model, cost of the same tokens on each
    agent: str = CLAUDE
    context: float = 0.0  # tokens each request carried, median
    spent_on: dict[str, float] = field(default_factory=dict)  # reading the chat again, new input, output -> dollars
    from_env: bool = False  # the window comes from CLAUDE_CODE_AUTO_COMPACT_WINDOW, not a setting
    change: Change | None = None

    def forecast(self) -> dict | None:
        """What moving the oversized models to auto should save."""
        e = self.to_auto
        if not e or e.low is None:
            return None
        models = [m for m, w in self.windows.items() if m in self.by_model and w > auto_window(m)]
        return {"models": models, "used": list(self.by_model), "share": e.share, "low": e.low, "high": e.high}

    def to_dict(self) -> dict:
        return _plain(self)

    def render(self) -> str:
        left_out = ", ".join(f"{m} ({n:,})" for m, n in self.unknown.items() if n)
        when = f" since {self.since}" if self.since else ""
        if not self.requests and left_out:
            return f"{self.agent}{when}: only requests to models whose price is not known here: {left_out}"
        if not self.requests:
            return f"No {self.agent} requests found on this computer{when}."
        lines = [
            f"{self.agent}{when}: {self.requests:,} requests in "
            f"{self.sessions:,} sessions, ${self.cost:,.2f} at list prices"
        ]
        lines += [f"  {label(m):<14} ${cost:>10,.2f}" for m, cost in self.by_model.items()]
        if left_out:
            lines.append(f"  Left out, price not known: {left_out}")
        for title, body in (
            ("What you paid for", self._kinds()),
            ("When Claude Code compacts the conversation", self._compaction()),
            ("What every session starts with", self._start()),
            ("The model", self._model()),
            ("Did your last change work?", self._change()),
        ):
            if body:
                lines += ["", title, *(f"  {line}" for line in body)]
        return "\n".join(lines)

    def _kinds(self) -> list[str]:
        total = sum(self.spent_on.values())
        if not total:
            return []
        lines = [f"{name:<28}{cost / total:>5.0%}  ${cost:,.2f}" for name, cost in self.spent_on.items()]
        return [*lines, f"A typical request carried {self.context:,.0f} tokens of conversation, and paid for all of them again."]

    def _compaction(self) -> list[str]:
        if self.agent != CLAUDE:
            return []
        lines = []
        e = self.to_auto
        if e:
            for m, w in self.windows.items():
                if m in self.by_model and w > auto_window(m):
                    lines.append(f"{label(m)} is set to {_short(w)}; \"auto\" is {_short(auto_window(m))}.")
            if not e.over:
                lines.append("None of your conversations got big enough for that to matter.")
            elif e.saved is None:
                lines += self._too_few(e)
            elif e.safe:
                lines += [
                    f"Going back to auto is worth trying. Replaying your history put this work at {e.share:.0%} less (${e.saved:,.0f}).",
                    f"Drawing your sessions again gave {e.low:.0%} to {e.high:.0%}, and compactions far worse than yours {e.if_worse:.0%}.",
                    "The replay missed its accuracy targets in testing, so the real saving could fall outside that range or",
                    "be nothing.",
                ]
                if self.from_env:
                    lines.append("To try it, remove CLAUDE_CODE_AUTO_COMPACT_WINDOW from the environment. Setting it again undoes it.")
                else:
                    sizes = {w for m, w in self.windows.items() if m in self.by_model and w > auto_window(m)}
                    undo = f"/autocompact {_exact(sizes.pop())}" if len(sizes) == 1 else "/autocompact with the size above"
                    lines.append(f"To try it, type /autocompact auto in Claude Code while using that model. {undo} undoes it.")
            else:
                lines += [f"On auto, this work might have cost {e.share:.0%} less, but that is not certain enough to act on:", _why_not(e)]
        elif any(m in self.by_model for m in self.windows):
            lines.append("You set a smaller window than \"auto\". What a bigger one would cost can't be told from your sessions.")
        else:
            lines.append("You are on \"auto\", the size Anthropic tunes for each model.")
        tried = [x for x in self.smaller if x.over and x.saved is not None]
        risky = [x for x in tried if not x.safe]
        if risky:
            x = min(risky, key=lambda x: x.if_worse)
            why = _why_not(x)
            lines.append(f"Don't go below auto: at {_short(x.window)}, {why[0].lower()}{why[1:]}")
        elif tried:
            lines.append("Smaller windows came out cheaper too, but not by enough evidence to go against the size Anthropic tunes.")
        return lines

    def _too_few(self, e: Estimate) -> list[str]:
        have, where = (e.recovery.events, e.recovery.sessions) if e.recovery else (0, 0)
        return [
            f"{e.over:,} of your requests were bigger than auto allows, so it would change something. Whether it saves",
            f"can't be told yet: that takes {MIN_COMPACTIONS} compactions on that model in {MIN_SESSIONS} sessions to learn from, and you have {have} in {where}.",
        ]

    def _start(self) -> list[str]:
        return [
            f"About {self.start:,.0f} tokens (median), your first message included, and every later request pays for them again.",
            f"Each {START:,} fewer would have saved about ${self.start_cost:,.2f} ({self.start_cost / self.cost:.1%}). "
            + ("/context in Claude Code shows what is in there." if self.agent == CLAUDE else "Instruction files and tool servers are in there."),
        ]

    def _model(self) -> list[str]:
        if not self.cheaper:
            return []
        model, other, now, then = self.cheaper
        return [
            f"The same tokens on {label(other)} would have cost ${then:,.0f} instead of ${now:,.0f} on {label(model)}.",
            f"It stays cheaper until it needs {now / then:.1f} times as many. Whether its work is as good can't be told from here:",
            "try it on a few tasks.",
        ]

    def _change(self) -> list[str]:
        c = self.change
        if not c:
            return []
        lines = [f"{_changed(c.was, c.now)}, first seen on {c.seen}."]
        if c.assumed:
            lines.append("The days before the first run are taken to have had the old setting.")
        if c.problem:
            return [*lines, c.problem]
        b, a = c.before, c.after
        rows = [
            ("prompts you typed", f"{b.prompts:,}", f"{a.prompts:,}", ""),
            ("cost per prompt", *_compare(b.cost / b.prompts, a.cost / a.prompts, "${:,.2f}")),
            ("requests per prompt", *_compare(b.requests / b.prompts, a.requests / a.prompts, "{:,.1f}")),
            ("context per request", *_compare(b.context, a.context, "{:,.0f}")),
        ]
        lines += [f"{'':<22}{'before':>10}{'after':>10}"]
        lines += [f"{name:<22}{x:>10}{y:>10}  {z}" for name, x, y, z in rows]
        if f := c.forecast:
            lines.append(f"The forecast was {f['share']:.0%} less (range {f['low']:.0%} to {f['high']:.0%}).")
        return [*lines, "This shows what changed, not why: no two weeks of work are alike."]


FOOTER = (
    f"List prices of {CHECKED}. On a subscription these are not your bill, and your limits may count usage another\n"
    "way. Savings are rough estimates from work you already did. They can't see whether the agent's answers\n"
    "would have been as good. Run this again after a change to see what really happened."
)


def _short(tokens: int) -> str:
    return f"{tokens // 1_000_000}M" if tokens % 1_000_000 == 0 else f"{tokens // 1000}K"


def _exact(tokens: int) -> str:
    return _short(tokens) if tokens % 1_000 == 0 else str(tokens)


def _why_not(e: Estimate) -> str:
    if e.if_worse <= 0:
        return f"It would have cost {-e.if_worse:.0%} more if compactions go worse than yours did."
    if e.without_one <= 0:
        return "The saving depends on a single session."
    return f"The range runs from {-e.low:.0%} more to {e.high:.0%} less."


def _changed(was: dict[str, int], now: dict[str, int]) -> str:
    parts = [
        f"{label(m)} went from {_short(was[m]) if m in was else 'auto'} to {_short(now[m]) if m in now else 'auto'}"
        for m in PRICES if was.get(m) != now.get(m)
    ]
    return "Every model's window changed" if len(parts) > 3 else ", ".join(parts) or "The window changed"


def _compare(before: float, after: float, form: str) -> tuple[str, str, str]:
    return form.format(before), form.format(after), f"{after / before - 1:+.0%}" if before else ""


def find_savings(
    ledger: Ledger, windows: dict[str, int], since: str = "", draws: int = DRAWS, agent: str = CLAUDE
) -> Savings:
    steps = ledger.steps()
    by_model: dict[str, float] = defaultdict(float)
    for stream in ledger.streams:
        for s, spent in zip(stream.steps, real_costs(stream.steps)):
            if s.counted:
                by_model[s.model] += spent
    cost = sum(by_model.values())
    by_model = dict(sorted(by_model.items(), key=lambda x: -x[1]))
    oversized = {m: auto_window(m) for m in by_model if windows.get(m, 0) > auto_window(m)}
    on_auto = {m for m in by_model if m not in windows or m in oversized} if agent == CLAUDE else set()
    smaller = [
        estimate(ledger, {m: w for m in on_auto if w < auto_window(m)}, draws)
        for w in SMALLER if any(w < auto_window(m) for m in on_auto)
    ]
    start_cost = sum(s.cost() - s.without(START).cost() for s in steps)
    top = next(iter(by_model), "")
    cheaper = None
    if other := CHEAPER.get(top):
        same = [s for s in steps if s.model == top]
        cheaper = top, other, sum(s.cost() for s in same), sum(s.cost(other) for s in same)
    spent_on = {"reading the chat again": 0.0, "new input": 0.0, "output": 0.0}
    for s in steps:
        p = s.price()
        spent_on["reading the chat again"] += s.read * p.read / 1e6
        spent_on["new input"] += s.new * s.new_price(p) / 1e6
        spent_on["output"] += s.out * p.out / 1e6
    return Savings(
        since, len(steps), len(ledger.sessions()), cost, by_model, dict(ledger.unknown), windows,
        estimate(ledger, oversized, draws) if oversized else None, smaller,
        median([s.steps[0].prompt for s in ledger.streams if not s.subagent] or [0]), start_cost, cheaper,
        agent, median([s.prompt for s in steps] or [0]), spent_on,
    )
