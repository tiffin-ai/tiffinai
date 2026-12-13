"""Synthetic Codex rollouts. All prices are dollars per million tokens."""

import json
from pathlib import Path

import pytest

from tiffinai import codex_usage
from tiffinai.codex_usage import codex_window, read_codex_ledger
from tiffinai.prices import auto_window, codex_auto_limit, known_model, price_of
from tiffinai.savings import Compaction, Step, windows_set

MODEL = "gpt-6.2-sol"
DAY = "2026-12-09"


def entry(kind, day=DAY, second=0, **payload):
    return {"timestamp": f"{day}T12:00:{second:02d}", "type": kind, "payload": payload}


def turn(model=MODEL, **fields):
    return entry("turn_context", model=model, effort="high", **fields)


def count(total=1, day=DAY, second=0, **changes):
    usage = dict(input_tokens=1000, cached_input_tokens=600, cache_write_input_tokens=100,
                 output_tokens=80, reasoning_output_tokens=30, total_tokens=1080)
    usage.update(changes)
    info = {"last_token_usage": usage, "total_token_usage": {k: v * total for k, v in usage.items()}}
    return entry("event_msg", day, second, type="token_count", info=info)


def record(response, total=1):
    info = count(total)["payload"]["info"]
    return entry("token_usage_record", response_id=response, usage=info["last_token_usage"],
                 thread_token_usage=info["total_token_usage"])


def message(text, **fields):
    return entry("response_item", type="message", role="user",
                 content=[{"type": "input_text", "text": text}], **fields)


def write(home, *entries, name="a", **meta):
    path = home / ".codex" / "sessions" / "2026" / "12" / "09" / f"{name}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [entry("session_meta", cwd="example", **{"id": name, **meta}), *entries]
    path.write_bytes(b"".join((x if isinstance(x, bytes) else json.dumps(x).encode()) + b"\n" for x in rows))
    return path


def test_cache_buckets_and_reasoning_are_subsets(tmp_path):
    write(tmp_path, turn(), record("one"), count(), count(second=1), count(2), record("two", 2))
    ledger = read_codex_ledger(tmp_path)
    assert ledger.streams[0].project == "example"
    first, second = ledger.steps()
    assert first == Step(MODEL, fresh=300, read=600, write_5m=100, out=80, day=DAY, id="one")
    assert second.id == "two"  # another request with exactly the same usage
    assert first.prompt == 1000
    # 300 ordinary, 600 cached, 100 default writes. The 30 reasoning tokens are in the 80.
    assert first.cost() == pytest.approx((300 * 2 + 600 * .10 + 100 * 2.50 + 80 * 10) / 1e6)
    assert sum(s.prompt + s.out for s in ledger.steps()) == 2160


def test_model_switch_and_old_cache_pricing(tmp_path):
    write(tmp_path, turn("gpt-5.3-codex"), count(), turn("gpt-5.4-mini"), count(2),
          turn("gpt-5.5"), count(3))
    first, mini, last = read_codex_ledger(tmp_path).steps()
    # No separate write price for these models. Every uncached token pays the input rate.
    assert first.cost() == pytest.approx((400 * 1.75 + 600 * .175 + 80 * 14) / 1e6)
    assert mini.cost() == pytest.approx((400 * .75 + 600 * .075 + 80 * 4.50) / 1e6)
    assert last.cost() == pytest.approx((400 * 5 + 600 * .50 + 80 * 30) / 1e6)


def test_long_context_boundary_and_write_lifetimes():
    short = Step("gpt-6.3-astra", fresh=100_000, read=150_000, write_5m=20_000, write_1h=2000, out=10_000)
    assert short.cost() == pytest.approx(.80 + .06 + .20 + .04 + .40)
    short.fresh += 1
    assert short.cost() == pytest.approx(1.600016 + .12 + .40 + .08 + .60)
    assert Step("gpt-5.4", fresh=300_000, out=1000).cost() == pytest.approx(1.50 + .0225)
    assert Step("gpt-5.3-codex", fresh=300_000).cost() == pytest.approx(.525)
    assert price_of("gpt-5.6-terra").write_5m == 2.50


def test_since_keeps_context_and_compaction_awaits_a_real_request(tmp_path):
    old = "2026-12-08"
    write(tmp_path, turn(), entry("event_msg", old, type="user_message", message="earlier"), count(day=old),
          entry("compacted"), count(day=old, second=1), entry("event_msg", type="token_count", info=None),
          entry("event_msg", type="user_message", message="now"), count(2),
          entry("compacted", trigger="manual"), count(3), count(4))
    stream, = read_codex_ledger(tmp_path, since=DAY).streams
    assert stream.prompts == {DAY: 1}
    assert [s.counted for s in stream.steps] == [False, True, True, True]
    assert [s.compacted for s in stream.steps] == [None, Compaction(True), Compaction(False), None]
    assert not read_codex_ledger(tmp_path, since="2026-12-10").streams


def test_unknown_model_is_left_out_once_and_consumes_compaction(tmp_path):
    rows = [turn("gpt-6-unknown"), entry("compacted"), count(), count(second=2)]
    write(tmp_path, *rows, turn(), count(2))
    write(tmp_path, *rows, name="b", forked_from_id="a")
    ledger = read_codex_ledger(tmp_path)
    assert known_model("gpt-6-unknown") == ""
    assert ledger.unknown == {"gpt-6-unknown": 1}
    assert ledger.steps()[0].compacted is None
    assert not read_codex_ledger(tmp_path, since="2026-12-10").unknown


@pytest.mark.parametrize("meta", [{"forked_from_id": "a"}, {"id": "a"}])
def test_resumed_and_forked_history_is_context_only(tmp_path, meta):
    prefix = [turn(), message("start"), count()]
    write(tmp_path, *prefix)
    write(tmp_path, *prefix, message("continue"), count(2), name="b", **meta)
    ledger = read_codex_ledger(tmp_path)
    assert len(ledger.sessions()) == 1
    assert len(ledger.steps()) == 2
    original, child = ledger.streams
    assert original.prompts == child.prompts == {DAY: 1}
    assert child.steps[0].copied and not child.steps[0].counted
    assert child.steps[0].id == original.steps[0].id
    assert not child.steps[1].copied and child.steps[1].counted


def test_response_identity_across_files_and_unrelated_equal_totals(tmp_path):
    write(tmp_path, turn(), count(), record("same"))
    write(tmp_path, turn(), record("same"), count(second=2), count(2), name="b")
    write(tmp_path, turn(), count(), record("different"), name="c")
    ledger = read_codex_ledger(tmp_path)
    assert len(ledger.sessions()) == 2
    assert len(ledger.steps()) == 3
    assert ledger.streams[1].steps[0].copied


@pytest.mark.parametrize("first", ["original", "fork"])
def test_fork_can_omit_usage_records_and_restamp_events(tmp_path, first):
    original, fork = ("a", "b") if first == "original" else ("b", "a")
    shared = turn(turn_id="first")
    write(tmp_path, shared, count(), record("same"), turn(turn_id="next"), count(2), name=original)
    write(tmp_path, shared, count(second=5), turn(turn_id="other"), count(2), name=fork, forked_from_id=original)
    ledger = read_codex_ledger(tmp_path)
    assert len(ledger.sessions()) == 1
    assert len(ledger.steps()) == 3
    assert ledger.streams[0].steps[0].id == ledger.streams[1].steps[0].id
    assert ledger.streams[1].steps[0].copied


def test_no_cumulative_usage_and_output_only_requests(tmp_path):
    row = count()
    del row["payload"]["info"]["total_token_usage"]
    write(tmp_path, turn(), row, row, count(input_tokens=0, cached_input_tokens=0, cache_write_input_tokens=0))
    first, second = read_codex_ledger(tmp_path).steps()
    assert first.prompt == 1000
    assert second.cost() == pytest.approx(80 * 10 / 1e6)


def test_explicit_prompts_take_precedence_and_subagents_do_not_type(tmp_path):
    write(tmp_path, turn(), message("injected"), message("typed"),
          entry("event_msg", type="user_message", message="typed"), count())
    source = {"subagent": {"thread_spawn": {"parent_thread_id": "a"}}}
    write(tmp_path, turn(), entry("event_msg", type="user_message", message="task"),
          count(second=3), name="b", source=source)
    parent, agent = read_codex_ledger(tmp_path).streams
    assert parent.prompts == {DAY: 1}
    assert agent.subagent and not agent.prompts and agent.session == parent.session


def test_response_items_exclude_injections(tmp_path):
    write(tmp_path, turn(), message("# AGENTS.md instructions for example"),
          message(" <environment_context>\nexample"), message("<turn_aborted>"),
          message("<subagent_notification>"), message("<skill>"), message(" "),
          entry("response_item", type="function_call_output", role="user", content="output"),
          message("do this", id="m1"), message("do this", id="m2"), count())
    assert read_codex_ledger(tmp_path).streams[0].prompts == {DAY: 2}


def test_bad_lines_files_and_context_only_totals(tmp_path, monkeypatch):
    assert not read_codex_ledger(tmp_path).streams
    bad = write(tmp_path, turn(), count())
    write(tmp_path, turn(), b"{", b"\xff", [], {"payload": [], "type": "event_msg"}, turn(model=[]),
          entry("event_msg", type="token_count", info={"last_token_usage": {"output_tokens": 12}}),
          entry("event_msg", type="token_count", info=[1]), count(input_tokens=-1),
          count(output_tokens="bad"), count(cached_input_tokens=1001),
          count(input_tokens=0, output_tokens=0, cached_input_tokens=0, cache_write_input_tokens=0),
          count(), name="b")
    original = Path.open

    def sometimes_denied(path, *args, **kwargs):
        if path == bad:
            raise PermissionError
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", sometimes_denied)
    assert len(read_codex_ledger(tmp_path).steps()) == 1


def test_codex_home_and_model_defaults(tmp_path, monkeypatch):
    write(tmp_path, turn(), count())
    root = tmp_path / ".codex"
    monkeypatch.setenv("CODEX_HOME", str(root))
    assert len(read_codex_ledger().steps()) == 1
    assert codex_window() is None
    (root / "config.toml").write_text("model_auto_compact_token_limit = 222000")
    assert codex_window() == 222000
    assert auto_window(MODEL) == 450_000
    assert auto_window("gpt-6.3-astra") == 244_800
    assert codex_auto_limit(272_000, 260_000) == 244_800
    assert codex_auto_limit(272_000, codex_window(root)) == 222_000
    assert MODEL not in windows_set(tmp_path, {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": "500k"})


@pytest.mark.parametrize("fallback", [True, False])
def test_window_is_a_positive_top_level_integer(tmp_path, monkeypatch, fallback):
    if fallback:
        monkeypatch.setattr(codex_usage, "tomllib", None)
    config = tmp_path / ".codex" / "config.toml"
    config.parent.mkdir()
    key = "model_auto_compact_token_limit"
    for bad in ("0", "-4", "true", '"120000"', "12.5", "oops", "1__2"):
        config.write_text(f"{key} = {bad}")
        assert codex_window(tmp_path) is None
    config.write_text(f"# {key} = 1\n[profiles.dev]\n{key} = 2")
    assert codex_window(tmp_path) is None
    config.write_text(f"{key} = 123_456 # tokens\n[profiles.dev]\n{key} = 2")
    assert codex_window(tmp_path) == 123_456
