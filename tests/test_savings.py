"""The replay is checked against sessions whose cost can be worked out by hand (Opus 5.5 list prices:
$0.20 a million to read the cache, $8 to write it for an hour, $20 for output)."""

import json
import os
from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tiffinai import savings
from tiffinai.cli import app
from tiffinai.prices import known_model, label
from tiffinai.report import ClaudeFolder
from tiffinai.savings import (
    AROUND,
    NONE,
    Compaction,
    Ledger,
    Recovery,
    Step,
    Stream,
    find_savings,
    last_change,
    learn_recovery,
    load_runs,
    note_run,
    read_ledger,
    replay,
    windows_set,
)
from tiffinai.text import estimate_tokens

OPUS = "claude-opus-5-5"
READ, WRITE, OUT = 0.20, 8.0, 20.0


def talk(*prompts: int, out: int = 1_000, compacted: dict[int, Compaction] | None = None, cold: tuple = ()) -> list[Step]:
    """A session whose context has these sizes. Each request writes only what is new, except the ones
    in ``cold``, where the cache had expired and all of it was written again."""
    steps, before = [], 0
    for k, size in enumerate(prompts):
        done = (compacted or {}).get(k)
        new = size if k in cold or k == 0 or done else max(0, size - before)
        steps.append(Step(OPUS, write_1h=new, read=size - new, out=out, compacted=done))
        before = size
    return steps


def dollars(written: float, read: float, out: float) -> float:
    return (written * WRITE + read * READ + out * OUT) / 1e6


def at(tokens: int) -> dict[str, float]:
    return {OPUS: tokens}


def test_with_nothing_changed_the_replay_is_the_real_cost():
    # grows, loses its cache, is cleared a little, is compacted, grows again
    steps = talk(50_000, 200_000, 210_000, 190_000, 60_000, 90_000, cold=(2,), compacted={4: Compaction(True, 4_000)})
    summary = dollars(0, 190_000, 4_000)
    assert replay(steps, {}, NONE) == (pytest.approx(sum(s.cost() for s in steps) + summary), 0)
    # and a limit that is never reached changes nothing
    assert replay(steps, at(500_000), NONE) == (pytest.approx(sum(s.cost() for s in steps) + summary), 0)


def test_an_added_compaction_by_hand():
    steps = talk(50_000, 290_000, 310_000, 320_000)
    recovery = Recovery(carried=30_000, written=0.5, extra=0, summary=5_000)
    expected = (
        dollars(50_000, 0, 1_000)
        + dollars(240_000, 50_000, 1_000)
        + dollars(0, 290_000, 5_000)  # writing the summary
        + dollars(40_000 + 20_000, 40_000, 1_000)  # 80K left, half of it written again, plus the 20K that was new
        + dollars(10_000, 100_000, 1_000)  # 100K now, where it really was 310K
    )
    assert replay(steps, at(300_000), recovery) == (pytest.approx(expected), 1)


def test_an_expired_cache_is_rewritten_at_the_size_the_context_would_have_had():
    steps = talk(50_000, 290_000, 310_000, 310_000, cold=(3,))
    recovery = Recovery(carried=0, written=0, extra=0, summary=0)
    before = replay(steps[:3], at(300_000), recovery)[0]
    assert replay(steps, at(300_000), recovery)[0] - before == pytest.approx(dollars(70_000, 0, 1_000))  # not 310K
    # the other way round: a dropped compaction leaves a bigger context to write again
    steps = talk(50_000, 290_000, 310_000, 500_000, 60_000, 60_000, cold=(5,), compacted={4: Compaction(True)})
    before = replay(steps[:5], at(300_000), recovery)[0]
    assert replay(steps, at(300_000), recovery)[0] - before == pytest.approx(dollars(260_000, 0, 1_000))  # not 60K


def test_a_cache_that_expired_before_a_compaction_makes_its_summary_expensive():
    steps = talk(50_000, 290_000, 310_000, cold=(2,))
    before = replay(steps[:2], at(300_000), NONE)[0]
    assert replay(steps, at(300_000), NONE)[0] - before == pytest.approx(
        dollars(290_000, 0, 0) + dollars(20_000, 50_000, 1_000)
    )


def test_recovery_is_counted_once_when_a_real_compaction_is_replaced():
    """Really: compacted at 480K, then 40K of growth, 25K of it recovery. Compacting earlier instead
    brings its own 25K, and must not keep the old one as well."""
    after_real = [60_000 + 1_600 * i for i in range(AROUND + 1)]
    steps = talk(50_000, 290_000, 310_000, *[480_000] * 40, *after_real, compacted={43: Compaction(True, 0)})
    recovery = Recovery(carried=10_000, written=1, extra=25_000, summary=0)

    def context_at_the_end(steps):  # what one more request with no new tokens reads from the cache
        more = [*steps, Step(OPUS, read=steps[-1].prompt)]
        (longer, added), (cost, _) = replay(more, at(300_000), recovery), replay(steps, at(300_000), recovery)
        assert added == 1
        return (longer - cost) / READ * 1e6

    # 60K after the added compaction, the 20K that was new, 170K of work, and its own recovery
    assert context_at_the_end(steps[:43]) == pytest.approx(60_000 + 20_000 + 170_000 + 25_000)
    # the real compaction is gone; of the 40K that followed it, only the 15K of work is left
    assert context_at_the_end(steps) == pytest.approx(275_000 + 15_000)


def test_work_long_after_a_dropped_compaction_is_not_taken_for_its_recovery():
    steps = talk(50_000, 290_000, 310_000, *[480_000] * 40, *[60_000] * 31, 70_000, compacted={43: Compaction(True, 0)})
    recovery = Recovery(carried=10_000, written=1, extra=25_000, summary=0)
    last = replay(steps, at(300_000), recovery)[0] - replay(steps[:-1], at(300_000), recovery)[0]
    assert last == pytest.approx(dollars(10_000, 275_000, 1_000))


def test_your_own_compactions_stay_until_something_changes_and_manual_ones_always():
    auto = talk(50_000, 290_000, 60_000, 90_000, compacted={2: Compaction(True, 0)})
    assert replay(auto, at(300_000), NONE)[0] == pytest.approx(sum(s.cost() for s in auto) + dollars(0, 290_000, 0))
    manual = talk(50_000, 290_000, 310_000, 60_000, 90_000, compacted={3: Compaction(False, 0)})
    tail = sum(s.cost() for s in manual[3:])
    head = replay(manual[:3], at(300_000), NONE)[0]
    assert replay(manual, at(300_000), NONE)[0] == pytest.approx(head + dollars(0, 70_000, 0) + tail)


def test_cleared_context_shrinks_in_the_replay_too():
    steps = talk(50_000, 290_000, 310_000, 155_000, 155_000)
    before = replay(steps[:4], at(300_000), NONE)[0]
    assert replay(steps, at(300_000), NONE)[0] - before == pytest.approx(dollars(0, 35_000, 1_000))  # 70K halved


def test_requests_before_the_period_set_the_scene_but_cost_nothing():
    steps = talk(50_000, 290_000, 310_000, 320_000)
    whole = replay(steps, at(300_000), NONE)[0]
    for s in steps[:3]:
        s.counted = False
    last = replay(steps, at(300_000), NONE)[0]
    assert last == pytest.approx(dollars(10_000, 70_000, 1_000))
    assert last < whole


def test_recovery_is_learned_from_undisturbed_compactions():
    before = [50_000 + 1_000 * i for i in range(AROUND)]  # grows 24K
    after = [80_000 + 2_000 * i for i in range(AROUND)]  # grows 48K
    steps = talk(*before, *after, compacted={AROUND: Compaction(True, 4_000)})
    got = learn_recovery([Stream("a", "p", steps)])
    assert (got.carried, got.written, got.extra, got.summary) == (30_000, 1, 24_000, 4_000)
    assert (got.events, got.sessions, got.enough) == (1, 1, False)
    assert learn_recovery([Stream("a", "p", steps[:-1])]) is None  # too little after it to tell


# --- reading transcripts ---


def request(msg_id: str, day: str = "2026-12-01", model: str = OPUS, **usage) -> dict:
    return {"type": "assistant", "timestamp": f"{day}T12:00:00Z", "message": {"id": msg_id, "model": model, "usage": usage}}


def typed(text: str, uuid: str, day: str = "2026-12-01") -> dict:
    return {"type": "user", "uuid": uuid, "timestamp": f"{day}T12:00:00Z", "message": {"content": text}}


def folder(tmp_path: Path, **files: list[dict]) -> ClaudeFolder:
    for name, lines in files.items():
        path = tmp_path / f"{name.replace('__', '/')}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(map(json.dumps, lines)) + "\nnot json\n", encoding="utf-8")
    return ClaudeFolder(tmp_path / "app", tmp_path, len(files))


def test_each_request_is_read_once_with_its_final_numbers(tmp_path):
    first = [
        typed("fix the login", "u1"),
        request("m1", input_tokens=10, cache_creation_input_tokens=300, cache_creation={"ephemeral_1h_input_tokens": 200}, output_tokens=1),
        request("m1", input_tokens=10, cache_creation_input_tokens=300, cache_creation={"ephemeral_1h_input_tokens": 200}, output_tokens=50),
        {"type": "system", "subtype": "compact_boundary", "compactMetadata": {"trigger": "manual"}},
        {"type": "user", "isCompactSummary": True, "message": {"content": "x" * 400}},
        request("m2", cache_read_input_tokens=100, output_tokens=5, speed="fast", inference_geo="us"),
        request("m3", model="<synthetic>", input_tokens=0),
        request("m4", model="claude-next-9", input_tokens=5),
    ]
    fork = [*first, typed("now the tests", "u2"), request("m5", cache_read_input_tokens=100, output_tokens=1)]
    where = folder(tmp_path, a=first, b=fork, a__subagents__x=[request("s1", model="claude-haiku-4-5-20251001", input_tokens=7)])
    os.utime(tmp_path / "a.jsonl", (1, 1))
    ledger = read_ledger([where])
    a, b, sub = ledger.streams
    one, two = a.steps
    assert (one.fresh, one.write_5m, one.write_1h, one.out, one.compacted) == (10, 100, 200, 50, None)
    assert one.cost() == pytest.approx((10 * 4 + 100 * 5 + 200 * 8 + 50 * 20) / 1e6)
    assert two.compacted == Compaction(auto=False, summary=estimate_tokens("x" * 400))
    assert two.cost() == pytest.approx((100 * 0.2 + 5 * 20) * 2 * 1.1 / 1e6)
    assert [s.counted for s in b.steps] == [False, False, True]  # the copied start is known, but not paid for twice
    assert (a.prompts, b.prompts) == ({"2026-12-01": 1}, {"2026-12-01": 1})
    assert (sub.session, sub.subagent, sub.steps[0].model) == ("a", True, "claude-haiku-4-5")
    assert dict(ledger.unknown) == {"claude-next-9": 1}


def test_a_compaction_copied_into_forks_is_one_piece_of_evidence(tmp_path):
    original = [
        request(f"m{i}", cache_read_input_tokens=50_000 + 1_000 * i, output_tokens=1) for i in range(2 * AROUND)
    ]
    original.insert(AROUND, {"type": "system", "subtype": "compact_boundary", "compactMetadata": {"trigger": "auto"}})
    forks = {f"f{i}": [*original, request(f"own{i}", cache_read_input_tokens=90_000, output_tokens=1)] for i in range(4)}
    ledger = read_ledger([folder(tmp_path, a=original, **forks)])
    recovery = learn_recovery(ledger.streams)
    assert len(ledger.streams) == 5 and len(ledger.steps()) == 2 * AROUND + 4
    assert (recovery.events, recovery.sessions) == (1, 1)
    assert len(ledger.sessions()) == 1  # drawn and left out together


@pytest.mark.parametrize("first", ["original", "fork"])
def test_a_fork_that_is_read_first_does_not_hide_what_followed_in_the_original(tmp_path, first):
    start = [request(f"m{i}", cache_read_input_tokens=50_000 + 1_000 * i, output_tokens=1) for i in range(2 * AROUND)]
    start.insert(AROUND, {"type": "system", "subtype": "compact_boundary", "compactMetadata": {"trigger": "auto"}})
    fork = [*start[: AROUND + 2], request("own", cache_read_input_tokens=90_000, output_tokens=1)]
    where = folder(tmp_path, original=start, fork=fork)
    for name in ("original", "fork"):
        os.utime(tmp_path / f"{name}.jsonl", (1, 1) if name == first else (2, 2))
    recovery = learn_recovery(read_ledger([where]).streams)
    assert (recovery.events, recovery.sessions) == (1, 1)


def test_recovery_is_only_learned_on_the_model_the_advice_is_about():
    sonnet = [long_session(f"s{i}") for i in range(6)]
    for stream in sonnet:
        for s in stream.steps:
            s.model = "claude-sonnet-5-5"
    opus = [Stream(f"o{i}", "app", talk(*[50_000 + 10_000 * j for j in range(80)])) for i in range(8)]
    got = find_savings(Ledger([*sonnet, *opus]), {OPUS: 1_000_000}, draws=5)
    assert got.to_auto.saved is None and "you have 0 in 0" in got.render()


def test_a_model_without_a_price_is_reported_and_hides_the_compaction_before_it(tmp_path):
    lines = [
        request("m1", input_tokens=50_000),
        {"type": "system", "subtype": "compact_boundary", "compactMetadata": {"trigger": "auto"}},
        request("m2", model="claude-next-9", input_tokens=20_000),
        request("m3", input_tokens=30_000),
    ]
    ledger = read_ledger([folder(tmp_path / "x", a=lines)])
    assert [s.compacted for s in ledger.streams[0].steps] == [None, None]
    only = read_ledger([folder(tmp_path / "y", a=[request("m9", model="claude-next-9", input_tokens=1)])])
    assert "price is not known here: claude-next-9 (1)" in find_savings(only, {}).render()


def test_only_the_days_asked_for_are_counted(tmp_path):
    where = folder(tmp_path, a=[request("m1", "2026-11-01", input_tokens=50_000), request("m2", input_tokens=60_000)], old=[request("m3", "2026-11-01", input_tokens=1)])
    ledger = read_ledger([where], "2026-12-01")
    assert [s.session for s in ledger.streams] == ["a"]
    assert [s.prompt for s in ledger.streams[0].steps] == [50_000, 60_000]
    assert [s.prompt for s in ledger.steps()] == [60_000]


# --- prices and settings ---


def test_prices_are_for_the_model_and_the_prompt():
    assert known_model("claude-opus-5-5[1m]") == known_model("claude-opus-5-5-20260901") == OPUS
    assert known_model("claude-opus-9") == known_model("gpt-6") == known_model("") == ""
    assert Step("claude-haiku-5-5", fresh=100_000).cost() == pytest.approx(0.01)
    assert Step("claude-haiku-5-5", fresh=100_001).cost() == pytest.approx(0.05, abs=1e-4)  # long prompts cost more
    assert [label(m) for m in (OPUS, "claude-sonnet-5")] == ["Opus 5.5", "Sonnet 5"]
    fast = Step(OPUS, fresh=100_000, fast=True)
    assert (fast.cost(), fast.cost("claude-sonnet-5-5")) == (pytest.approx(0.8), pytest.approx(0.2))  # Sonnet has no fast mode


def test_windows_come_from_the_environment_then_the_model_then_every_model(tmp_path):
    settings = tmp_path / ".claude" / "settings.json"
    assert windows_set(tmp_path, {}) == {}
    settings.parent.mkdir()
    settings.write_text("{broken", encoding="utf-8")
    assert windows_set(tmp_path, {}) == {}
    settings.write_text(json.dumps({"modelSettings": {OPUS: {"autoCompactWindow": 1_000_000}, "claude-sonnet-5-5": {"autoCompactWindow": "auto"}}}), encoding="utf-8")
    assert windows_set(tmp_path, {}) == {OPUS: 1_000_000}
    settings.write_text(json.dumps({"autoCompactWindow": "500k", "modelSettings": {OPUS: {"autoCompactWindow": "auto"}}}), encoding="utf-8")
    got = windows_set(tmp_path, {})
    assert OPUS not in got and got["claude-sonnet-5-5"] == 500_000
    assert windows_set(tmp_path, {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": "200000"})[OPUS] == 200_000
    assert windows_set(tmp_path, {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": "oops"}) == got


# --- what it advises ---


def long_session(name: str, carried: int = 20_000, recovery: int = 0) -> Stream:
    """Grows to 900K, is compacted, and grows again: what a 1M window looks like."""
    up = [50_000 + 10_000 * i for i in range(86)]
    again = [50_000 + carried + 10_000 * i + min(recovery, recovery // 10 * i) for i in range(40)]
    return Stream(name, "app", talk(*up, *again, compacted={86: Compaction(True, 4_000)}), {"2026-12-01": 40})


def test_a_bigger_window_than_auto_is_flagged_when_every_check_agrees():
    ledger = Ledger([long_session(f"s{i}") for i in range(6)])
    got = find_savings(ledger, {OPUS: 1_000_000}, draws=20)
    e = got.to_auto
    assert e.safe and 0 < e.low <= e.share <= e.high and 0 < e.if_worse < e.share
    assert e.saved == pytest.approx(e.share * got.cost)
    text = got.render()
    assert 'Opus 5.5 is set to 1M; "auto" is 400K.' in text and "/autocompact auto" in text
    got.from_env = True
    assert "remove CLAUDE_CODE_AUTO_COMPACT_WINDOW" in got.render()


def varied() -> Ledger:
    """Sessions that differ in size and in how well they recovered, some too small to save anything themselves."""
    small = [
        Stream(f"t{i}", "app", talk(*[50_000 + 1_000 * j for j in range(30)], *[55_000 + 40_000 * i + 2_000 * i * j for j in range(30)], compacted={30: Compaction(True, 4_000)}))
        for i in range(3)
    ]
    return Ledger([long_session("a"), long_session("b", 60_000, 30_000), long_session("c", 5_000, 60_000), *small])


def test_the_numbers_without_one_session_cover_every_session_that_matters(monkeypatch):
    ledger, windows = varied(), {OPUS: 400_000}
    got = savings.estimate(ledger, windows, draws=5)
    monkeypatch.setattr(savings, "MIN_COMPACTIONS", 1)
    monkeypatch.setattr(savings, "MIN_SESSIONS", 1)
    without = {s.session: savings.estimate(Ledger([x for x in ledger.streams if x is not s]), windows, draws=1).share for s in ledger.streams}
    assert got.without_one == pytest.approx(min(without.values()))
    assert len({round(x, 6) for x in without.values()}) == len(without)


def test_the_range_learns_recovery_again_from_every_draw(monkeypatch):
    learned = []
    average = savings.average
    monkeypatch.setattr(savings, "average", lambda *a: learned.append(average(*a)) or learned[-1])
    ledger = Ledger([long_session(f"s{i}", 10_000 + 8_000 * i, 3_000 * i) for i in range(6)])
    got = savings.estimate(ledger, {OPUS: 400_000}, draws=40)
    assert got.low < got.share < got.high
    assert len({r.carried for r in learned[-40:]}) > 10


def test_far_worse_is_the_worst_of_three_ways_to_be_worse():
    """A costlier recovery can come out cheaper, by moving the next compaction to before the cache expires."""
    steps = talk(50_000, 350_000, 370_000, 600_000, 650_000, 650_000, cold=(5,))
    assert replay(steps, at(367_000), Recovery(20_000, 1, 0, 4_000))[0] < replay(steps, at(367_000), NONE)[0]
    ledger = varied()
    worse = learn_recovery(ledger.streams).far_worse()
    assert len(worse) == 3
    spent = sum(replay(s.steps, {}, NONE)[0] for s in ledger.streams)
    shares = [1 - sum(replay(s.steps, at(367_000), w)[0] for s in ledger.streams) / spent for w in worse]
    assert savings.estimate(ledger, {OPUS: 400_000}, draws=1).if_worse == pytest.approx(min(shares))


def test_no_advice_when_one_session_makes_the_whole_saving():
    short = [Stream(f"t{i}", "app", talk(*[50_000 + 1_000 * j for j in range(30)], *[60_000 + 1_000 * j for j in range(30)], compacted={30: Compaction(True)})) for i in range(6)]
    got = find_savings(Ledger([long_session("big"), *short]), {OPUS: 1_000_000}, draws=20)
    assert got.to_auto.saved > 0 and got.to_auto.without_one == 0 and not got.to_auto.safe
    assert "not certain enough" in got.render() and "/autocompact auto" not in got.render()


def test_too_few_compactions_give_no_estimate():
    got = find_savings(Ledger([long_session("only")]), {OPUS: 1_000_000}, draws=20)
    e = got.to_auto
    assert e.saved is None and not e.safe and got.forecast() is None
    assert e.over == sum(s.prompt >= 367_000 for s in long_session("only").steps)
    text = got.render()
    assert f"{e.over} of your requests were bigger than auto allows" in text and "you have 1 in 1" in text
    assert "% less" not in text


def test_going_below_auto_is_never_recommended():
    for ledger in (varied(), Ledger([long_session(f"s{i}", 1_000) for i in range(6)])):
        got = find_savings(ledger, {}, draws=10)
        assert got.to_auto is None and 'You are on "auto"' in got.render()
        assert "/autocompact" not in got.render()


def test_auto_is_left_alone_and_nothing_to_read_is_fine():
    got = find_savings(Ledger([Stream("s", "app", talk(50_000, 60_000), {})]), {})
    assert got.to_auto is None and 'You are on "auto"' in got.render()
    assert got.start == 50_000
    assert got.start_cost == pytest.approx(dollars(10_000, 10_000, 0))  # written once, read once
    tiny = find_savings(Ledger([Stream("s", "app", [Step(OPUS, read=5_000, write_1h=1)])]), {})
    assert tiny.start_cost == pytest.approx(tiny.cost)  # never more than was there
    haiku = find_savings(Ledger([Stream("s", "app", [Step("claude-haiku-5-5", read=101_000, out=10_000)])]), {})
    assert haiku.start_cost == pytest.approx(0.02414)  # 91K is below the size where Haiku costs more
    assert got.cheaper[:2] == (OPUS, "claude-sonnet-5-5") and got.cheaper[3] == pytest.approx(got.cheaper[2] / 2)
    assert "No Claude Code requests found" in find_savings(Ledger(), {}).render()


# --- checking a forecast later ---


def days_of_work(project: str, day: str, requests: int, size: int) -> Stream:
    steps = [Step(OPUS, read=size, day=day) for _ in range(requests)]
    return Stream(f"{project}{day}", project, steps, {day: 40})


FORECAST = {"models": [OPUS], "used": [OPUS], "share": 0.2, "low": 0.1, "high": 0.3}


def test_a_change_is_compared_with_the_frozen_forecast():
    runs = note_run([], "2026-12-01", {OPUS: 1_000_000}, FORECAST)
    runs = note_run(runs, "2026-12-05", {OPUS: 1_000_000}, {**FORECAST, "share": 0.9})
    assert len(runs) == 1 and runs[0]["last"] == "2026-12-05" and runs[0]["forecast"]["share"] == 0.2
    assert last_change(runs, Ledger()) is None
    runs = note_run(runs, "2026-12-08", {}, None)
    ledger = Ledger([
        days_of_work("app", "2026-12-03", 100, 400_000),
        days_of_work("app", "2026-12-06", 100, 900_000),  # between the two runs: which setting it had is not known
        days_of_work("app", "2026-12-09", 120, 200_000),
    ])
    got = find_savings(ledger, {}, draws=5)
    got.change = last_change(runs, ledger)
    text = got.render()
    assert "Opus 5.5 went from 1M to auto, first seen on 2026-12-08." in text
    assert "before the first run are taken to have had the old setting" in text
    assert "-40%" in text and "+20%" in text and "-50%" in text  # cost per prompt, requests per prompt, context
    assert "The forecast was 20% less" in text


def test_a_forecast_is_only_held_against_the_change_it_was_about():
    """auto, then 1M, then 250K: the forecast was about going back to auto, and the first days were on auto."""
    runs = note_run([], "2026-12-01", {}, None)
    runs = note_run(note_run(runs, "2026-12-03", {OPUS: 1_000_000}, FORECAST), "2026-12-05", {OPUS: 1_000_000}, None)
    ledger = Ledger([
        days_of_work("app", "2026-11-30", 100, 900_000),
        days_of_work("app", "2026-12-04", 100, 400_000),
        days_of_work("app", "2026-12-09", 100, 400_000),
    ])
    smaller = last_change(note_run(runs, "2026-12-08", {OPUS: 250_000}, None), ledger)
    assert smaller.forecast is None and not smaller.assumed
    assert smaller.before.requests == 100 and smaller.before.cost == pytest.approx(smaller.after.cost)
    assert last_change(note_run(runs, "2026-12-08", {}, None), ledger).forecast == FORECAST
    other_model_too = {"claude-sonnet-5-5": 200_000}
    assert last_change(note_run(runs, "2026-12-08", other_model_too, None), ledger).forecast == FORECAST  # not one you use
    runs[-1]["forecast"] = {**FORECAST, "used": [OPUS, "claude-sonnet-5-5"]}
    assert last_change(note_run(runs, "2026-12-08", other_model_too, None), ledger).forecast is None
    runs[-1]["forecast"] = {"share": "?"}
    assert last_change(note_run(runs, "2026-12-08", {}, None), ledger).forecast is None


def test_the_check_afterwards_counts_the_same_costs_as_the_forecast():
    stream = long_session("a")
    for s in stream.steps:
        s.day = "2026-12-03"
    whole = replay(stream.steps, {}, NONE)[0]
    assert savings.period(Ledger([stream]), "2026-12-02", "2026-12-04").cost == pytest.approx(whole)
    assert find_savings(Ledger([stream]), {}, draws=1).cost == pytest.approx(whole)
    assert whole > sum(s.cost() for s in stream.steps)  # the summary is in both


def test_undo_gives_back_the_size_you_had():
    ledger = Ledger([long_session(f"s{i}") for i in range(6)])
    assert "/autocompact 600K undoes it" in find_savings(ledger, {OPUS: 600_000}, draws=5).render()
    assert "/autocompact 555500 undoes it" in find_savings(ledger, {OPUS: 555_500}, draws=5).render()


def test_a_change_is_not_judged_too_early_or_on_different_work():
    runs = note_run(note_run([], "2026-12-05", {OPUS: 1_000_000}, None), "2026-12-08", {}, None)
    before = days_of_work("app", "2026-12-03", 100, 400_000)
    assert "Too early" in last_change(runs, Ledger([before])).problem
    assert "different work" in last_change(runs, Ledger([before, days_of_work("other", "2026-12-09", 100, 400_000)])).problem


def test_the_command_remembers_its_forecast(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("CLAUDE_CODE_AUTO_COMPACT_WINDOW", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    where = tmp_path / ".claude" / "projects" / "app"
    where.mkdir(parents=True)
    day = date.today().isoformat()
    folder(where, s=[{**request("m1", day, input_tokens=50_000), "cwd": str(tmp_path)}])
    for _ in range(2):
        r = CliRunner().invoke(app, ["labs", "savings"])
        assert r.exit_code == 0, r.output
    assert "1 requests in 1 sessions" in r.output
    memory = tmp_path / ".tiffinai" / "savings.json"
    assert load_runs(memory) == [{"first": day, "last": day, "windows": {}, "forecast": None}]
    assert json.loads(CliRunner().invoke(app, ["labs", "savings", "--json"]).output)["Claude Code"]["requests"] == 1
    for broken in ("{", "[]", '{"runs": [1]}', '{"runs": [{"windows": 1, "first": "x", "last": "y"}]}'):
        memory.write_text(broken, encoding="utf-8")
        assert load_runs(memory) == []
        assert CliRunner().invoke(app, ["labs", "savings"]).exit_code == 0


def test_the_command_keeps_a_real_forecast_through_a_change(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("CLAUDE_CODE_AUTO_COMPACT_WINDOW", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setattr(savings, "read_ledger", lambda folders, since: Ledger([long_session(f"s{i}") for i in range(6)]))
    settings = tmp_path / ".claude" / "settings.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"modelSettings": {OPUS: {"autoCompactWindow": 1_000_000}}}), encoding="utf-8")
    assert "/autocompact auto" in CliRunner().invoke(app, ["labs", "savings"]).output
    made = load_runs(tmp_path / ".tiffinai" / "savings.json")[0]["forecast"]
    assert made["models"] == [OPUS] and 0 < made["low"] <= made["share"] <= made["high"]
    settings.write_text("{}", encoding="utf-8")
    assert "went from 1M to auto" in CliRunner().invoke(app, ["labs", "savings"]).output
    runs = load_runs(tmp_path / ".tiffinai" / "savings.json")
    assert [r["windows"] for r in runs] == [{OPUS: 1_000_000}, {}] and runs[0]["forecast"] == made


def test_what_the_money_went_on_adds_up():
    steps = talk(50_000, 60_000, 80_000)
    got = find_savings(Ledger([Stream("s", "app", steps)]), {})
    assert got.spent_on == {
        "reading the chat again": pytest.approx(dollars(0, 110_000, 0)),
        "new input": pytest.approx(dollars(80_000, 0, 0)),
        "output": pytest.approx(dollars(0, 0, 3_000)),
    }
    assert sum(got.spent_on.values()) == pytest.approx(got.cost)
    assert "A typical request carried 60,000 tokens" in got.render()


def test_codex_gets_its_own_report_without_claude_codes_advice(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    day = date.today().isoformat()
    path = tmp_path / ".codex" / "sessions" / "s.jsonl"
    path.parent.mkdir(parents=True)

    def counted(n: int, prompt: int, cached: int) -> dict:
        last = {"input_tokens": prompt, "cached_input_tokens": cached, "output_tokens": 1_000}
        total = {"input_tokens": prompt * n, "output_tokens": 1_000 * n}
        info = {"last_token_usage": last, "total_token_usage": total}
        return {"type": "event_msg", "timestamp": f"{day}T12:00:0{n}Z", "payload": {"type": "token_count", "info": info}}

    lines = [
        {"type": "session_meta", "payload": {"id": "s", "cwd": "app"}},
        {"type": "turn_context", "payload": {"turn_id": "t", "model": "gpt-6.3-astra"}},
        counted(1, 20_000, 0), counted(2, 30_000, 20_000),
    ]
    path.write_text("\n".join(map(json.dumps, lines)), encoding="utf-8")
    out = CliRunner().invoke(app, ["labs", "savings"]).output
    # 30K new at $8 a million, 20K cached at $0.40, 2K of output at $40
    assert "2 requests in 1 sessions, $0.33" in out
    assert "Claude Code" not in out and "autocompact" not in out
    assert "The same tokens on gpt-6.2-sol" in out
    assert out.count("List prices of") == 1
    path.unlink()
    assert "No Claude Code or Codex requests found" in CliRunner().invoke(app, ["labs", "savings"]).output
