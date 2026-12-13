"""List prices in dollars per million tokens and default compaction sizes.

Checked against https://platform.claude.com/docs/en/about-claude/pricing and
https://code.claude.com/docs/en/model-config on CHECKED. A model that is not listed is never guessed at:
its tokens are left out and the report says so.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

CHECKED = "2026-12-13"


@dataclass(frozen=True)
class Price:
    fresh: float  # input that was not cached
    write_5m: float
    write_1h: float
    read: float
    out: float

    def times(self, n: float) -> Price:
        return replace(self, **{k: v * n for k, v in vars(self).items()}) if n != 1 else self


def _price(fresh: float, read: float, out: float) -> Price:
    return Price(fresh, fresh * 1.25, fresh * 2, read, out)


PRICES = {
    "claude-fable-5-2": _price(8, 0.20, 40),
    "claude-fable-5-1": _price(10, 0.25, 50),
    "claude-fable-5": _price(10, 1, 50),
    "claude-opus-5-5": _price(4, 0.20, 20),
    "claude-opus-5": _price(5, 0.50, 25),
    "claude-opus-4-8": _price(5, 0.50, 25),
    "claude-opus-4-7": _price(5, 0.50, 25),
    "claude-opus-4-6": _price(5, 0.50, 25),
    "claude-opus-4-5": _price(5, 0.50, 25),
    "claude-sonnet-5-5": _price(2, 0.10, 10),
    "claude-sonnet-5": _price(2, 0.20, 10),
    "claude-sonnet-4-6": _price(3, 0.30, 15),
    "claude-sonnet-4-5": _price(3, 0.30, 15),
    "claude-haiku-5-5": _price(0.10, 0.01, 0.50),
    "claude-haiku-4-5": _price(1, 0.10, 5),
}
# The only Claude model that costs more on long prompts: above this many tokens, the whole request does.
LONG_PROMPT = 100_000
LONG_PRICES = {"claude-haiku-5-5": _price(0.50, 0.05, 2.50)}
# Fast mode doubles every price, on the models that have it. US-only inference adds a tenth.
FAST_MODELS = frozenset({"claude-fable-5-2", "claude-opus-5-5", "claude-opus-5"})

# Claude Code's "auto" window: 400K on models with a native 1M window, 200K on the others. Compaction
# runs a little before the window is full (about 367K of 400K, and 967K of 1M).
AUTO_WINDOW = 400_000
SMALL_WINDOW = 200_000
SMALL_WINDOW_MODELS = frozenset(
    {"claude-opus-4-6", "claude-opus-4-5", "claude-sonnet-4-6", "claude-sonnet-4-5", "claude-haiku-4-5"}
)
HEADROOM = 33_000


# https://developers.openai.com/api/docs/pricing.md (Standard, checked 2026-12-13).
# Keep these separate: Claude Code settings apply to every model in PRICES.
# Step's two write buckets stand for 30m (default) and 12h here. Older models
# have no separate cache-write charge, so writes cost ordinary input.
def _openai(fresh: float, read: float, out: float, write: float | None = None) -> Price:
    return Price(fresh, write or fresh, 2 * write if write else fresh, read, out)


CODEX_PRICES = {
    "gpt-6.3-astra": _openai(8, 0.40, 40, 10),
    "gpt-6.2-astra": _openai(8, 0.40, 40, 10),
    "gpt-6.2-sol": _openai(2, 0.10, 10, 2.50),
    "gpt-6.1-sol": _openai(2, 0.10, 10, 2.50),
    "gpt-6.1-terra": _openai(1, 0.05, 5, 1.25),
    "gpt-6-astra": _openai(10, 1, 50, 12.50),
    "gpt-6-sol": _openai(2, 0.20, 10, 2.50),
    "gpt-6-luna": _openai(0.10, 0.01, 0.50, 0.125),
    "gpt-5.6-sol": _openai(5, 0.50, 30, 6.25),
    "gpt-5.6-terra": _openai(2, 0.20, 12, 2.50),
    "gpt-5.6-luna": _openai(0.20, 0.02, 1.20, 0.25),
    "gpt-5.5": _openai(5, 0.50, 30),
    "gpt-5.4": _openai(2.50, 0.25, 15),
    "gpt-5.4-mini": _openai(0.75, 0.075, 4.50),
    "gpt-5.4-nano": _openai(0.20, 0.02, 1.25),
    "gpt-5.3-codex": _openai(1.75, 0.175, 14),
    "gpt-5.2": _openai(1.75, 0.175, 14),
    "gpt-5.1": _openai(1.25, 0.125, 10),
}
# Above 272K input the whole request costs 2x for input and 1.5x for output.
CODEX_LONG = {m for m in CODEX_PRICES if m.startswith(("gpt-6", "gpt-5.6"))} | {"gpt-5.5", "gpt-5.4"}


# ModelInfo::auto_compact_token_limit caps the model or config.toml override
# (model_auto_compact_token_limit) at 90% of the resolved context window.
# https://github.com/openai/codex/blob/main/codex-rs/protocol/src/openai_models.rs
# https://github.com/openai/codex/blob/main/codex-rs/models-manager/models.json
def codex_auto_limit(context_window: int, override: int | None = None) -> int:
    limit = context_window * 9 // 10
    return min(limit, override) if override is not None else limit


def known_model(name: str) -> str:
    """The listed model a transcript's model name stands for ('claude-haiku-4-5-20251001', 'x[1m]'), or ''."""
    if name in CODEX_PRICES:
        return name
    name = name.split("[")[0]
    if name in PRICES:
        return name
    base, _, date = name.rpartition("-")
    return base if base in PRICES and len(date) == 8 and date.isdigit() else ""


def price_of(model: str, prompt_tokens: int | float = 0, fast: bool = False, us_only: bool = False) -> Price:
    if model in CODEX_PRICES:
        price = CODEX_PRICES[model]
        if prompt_tokens > 272_000 and model in CODEX_LONG:
            return replace(price.times(2), out=price.out * 1.5)
        return price
    price = LONG_PRICES[model] if model in LONG_PRICES and prompt_tokens > LONG_PROMPT else PRICES[model]
    return price.times((2.0 if fast and model in FAST_MODELS else 1.0) * (1.1 if us_only else 1.0))


def auto_window(model: str) -> int:
    if model in CODEX_PRICES:
        context = 500_000 if model in {"gpt-6.2-sol", "gpt-6.1-sol", "gpt-6.1-terra"} else 272_000
        return codex_auto_limit(context)
    return SMALL_WINDOW if model in SMALL_WINDOW_MODELS else AUTO_WINDOW


def label(model: str) -> str:
    """claude-opus-5-5 -> Opus 5.5"""
    if model in CODEX_PRICES:
        return model
    family, _, version = model.removeprefix("claude-").partition("-")
    return f"{family.capitalize()} {version.replace('-', '.')}"
