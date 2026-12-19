"""What switching models in the middle of a conversation costs, simulated at list prices. No model is called.

Three ways to run the same sequence of requests in one Claude Code conversation:
  stay      the user's model for everything (Opus 5.5 here)
  follow    whatever routing recommends for each request, switching whenever it changes
  weighed   what `tiffinai labs session --auto` does: switch down only when this request pays for the switch and
            for the likely way back (managed.weigh_switch); switch up whenever the task needs it

The model of a conversation: it starts at BASE tokens (Claude Code's system prompt and tools); each request adds
its prompt and its output; each request makes several model calls, each reading the whole conversation. On the
same model the conversation is read from cache; after a switch the first call writes it into the new model's cache
(5-minute price) and the rest read it. Compaction shrinks the conversation to COMPACTED. Output sizes and calls per
request are rough guesses (managed.OUTPUT_GUESS); nothing here was measured on a real conversation, so read the
results as the shape of the trade-off, not as savings.

    uv run python benchmarks/switching.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from tiffinai.managed import OUTPUT_GUESS, weigh_switch  # noqa: E402
from tiffinai.prices import PRICES  # noqa: E402
from tiffinai.routing import AGENTS, NEEDS  # noqa: E402

BASE = 20_000
COMPACTED = 15_000
PROMPT = 500
CALLS = {"trivial": 2, "simple": 4, "standard": 8, "complex": 15}
USER_MODEL = "claude-opus-5-5"

SCENARIOS = {
    "short: two small requests": ["trivial", "simple"],
    "medium: work, then small follow-ups": ["standard", "standard", "trivial", "simple", "trivial"],
    "long: hard work, then a typo": ["complex"] * 6 + ["trivial"],
    "long: alternating sizes": ["complex", "trivial", "complex", "trivial", "complex", "trivial", "complex", "trivial"],
    "after compaction: a typo": ["complex"] * 6 + ["compact", "trivial"],
    "standard after complex": ["complex"] * 4 + ["standard", "standard"],
}


def model_for(complexity: str) -> str:
    tier = NEEDS[complexity][0]
    return AGENTS["claude"].models[tier] if tier else USER_MODEL


def chance_back(model: str, done: list[str]) -> float:
    """As Session.return_chance: the share of the last four requests that needed ``model`` or more."""
    order = list(AGENTS["claude"].models.values())
    needed = [model_for(c) for c in done[-4:]]
    return sum(order.index(m) >= order.index(model) for m in needed if m in order) / len(needed) if needed and model in order else 0.0


def run(sequence: list[str], policy: str) -> tuple[float, int]:
    context, model, cost, switches, done = BASE, USER_MODEL, 0.0, 0, []
    for step in sequence:
        if step == "compact":
            context = COMPACTED
            continue
        wanted = model_for(step)
        if policy == "follow":
            chosen = wanted
        elif policy == "weighed":
            chosen = wanted if wanted == model or weigh_switch(model, wanted, context, step, chance_back(model, done)).worth else model
        else:
            chosen = USER_MODEL
        p = PRICES[chosen]
        out, calls = OUTPUT_GUESS[step], CALLS[step]
        context += PROMPT
        for call in range(calls):
            if call == 0 and chosen != model:
                cost += context * p.write_5m / 1e6
            else:
                cost += context * p.read / 1e6
            written = out // calls
            cost += written * p.out / 1e6
            context += written
        switches += chosen != model
        model = chosen
        done.append(step)
    return cost, switches


def main() -> None:
    print(f"{'Scenario':<40}{'stay':>9}{'follow':>16}{'weighed':>16}")
    for name, seq in SCENARIOS.items():
        stay, _ = run(seq, "stay")
        follow, fs = run(seq, "follow")
        weighed, ws = run(seq, "weighed")
        print(f"{name:<40}${stay:>7.3f}  ${follow:>7.3f} ({fs} sw)  ${weighed:>7.3f} ({ws} sw)")
    print("\nList prices (prices.py); output sizes and calls per request are guesses. A simulation, not a measurement.")


if __name__ == "__main__":
    main()
