"""Read Codex rollouts locally, keeping only usage and prompt counts."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .prices import CODEX_PRICES
from .report import _local_day
from .savings import Compaction, Ledger, Step, Stream

try:
    import tomllib
except ImportError:  # Python 3.10
    tomllib = None


def _home(home: Path | None) -> Path:
    if home is None:
        return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
    # Accept either a user home (as in savings.windows_set) or the Codex directory.
    return home / ".codex" if (home / ".codex").is_dir() else home


def codex_window(home: Path | None = None) -> int | None:
    """The user's explicit auto-compact threshold, or None for the model default."""
    key = "model_auto_compact_token_limit"
    try:
        text = (_home(home) / "config.toml").read_text(encoding="utf-8-sig")
        if tomllib is not None:
            value = tomllib.loads(text).get(key)
            return value if type(value) is int and value > 0 else None
        # On 3.10 read just a top-level decimal integer. Stop at the first table
        # or multiline string rather than picking up settings inside it.
        for line in text.splitlines():
            if line.lstrip().startswith("[") or '"""' in line or "'''" in line:
                break
            if match := re.fullmatch(rf"\s*{key}\s*=\s*\+?([1-9](?:_?[0-9])*)\s*(?:#.*)?", line):
                return int(match[1])
    except (OSError, ValueError, RecursionError):
        pass
    return None


def _entries(path: Path):
    with path.open("rb") as lines:
        for line in lines:
            try:
                entry = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(entry, dict) and isinstance(entry.get("payload"), dict):
                yield entry.get("type"), entry["payload"], str(entry.get("timestamp") or "")


# Older rollouts have explicit user_message events. In newer ones the user role
# also carries instructions, environment updates, tool notifications and summaries.
_INJECTED = (
    "# AGENTS.md instructions", "<environment_context>", "<user_instructions>",
    "<permissions instructions>", "<permissions_instructions>", "<collaboration_mode>",
    "<turn_aborted>", "<subagent_notification>", "<agent_notification>", "<skill>",
    "<developer_instructions>", "<environment_details>", "<context_summary>",
    "<system-reminder>", "<local_command", "<command-name>", "<task-notification>",
    "<ide_opened_file>", "<ide_selection>", "<hook", "<app-context>",
    "Another language model started to solve this problem",
)


def _prompt(payload: dict) -> str:
    content = payload.get("message", payload.get("content"))
    if isinstance(content, list):
        content = "\n".join(
            b["text"] for b in content if isinstance(b, dict) and b.get("type") == "input_text"
            and isinstance(b.get("text"), str) and not b["text"].lstrip().startswith(_INJECTED)
        )
    if not isinstance(content, str) or content.lstrip().startswith(_INJECTED):
        return ""
    return content.strip()


def _total(usage: object) -> tuple[int, ...]:
    """An unchanged cumulative count is a repeated notification, even at a new timestamp."""
    if isinstance(usage, dict):
        for keys in (("input_tokens", "output_tokens"), ("total_tokens",)):
            values = tuple(usage.get(k) for k in keys)
            if all(type(v) is int and v >= 0 for v in values) and any(values):
                return values
    return ()


def _step(usage: object, model: str, day: str) -> Step | None:
    if not isinstance(usage, dict) or "input_tokens" not in usage:
        return None
    counts = [usage.get(k, 0) for k in ("input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens")]
    if any(type(n) is not int or n < 0 for n in counts):
        return None
    prompt, read, written, out = counts
    if not (prompt or out) or read + written > prompt:
        return None  # e.g. a context estimate with only total_tokens populated
    # Both cache categories are included in input, reasoning is included in
    # output. Rollouts give a single write count, so use the default 30m rate.
    return Step(model, fresh=prompt - read - written, read=read, write_5m=written, out=out, day=day)


def _read_file(path: Path, since: str, seen: dict[str, str], ids: dict[str, str], unknown: dict[str, int]) -> Stream:
    stream = Stream(path.stem, "", [])
    model = turn = ""
    pending = None
    events, messages = {}, {}
    requests: dict[tuple, Step] = {}
    responses: dict[tuple, str] = {}
    for kind, p, stamp in _entries(path):
        if kind == "session_meta":
            stream.project = str(p.get("cwd") or "")
            source = p.get("source")
            sub = source.get("subagent") if isinstance(source, dict) else None
            stream.subagent = bool(sub) or source == "subagent"
            spawn = sub.get("thread_spawn") if isinstance(sub, dict) else None
            parent = spawn.get("parent_thread_id") if isinstance(spawn, dict) else None
            stream.session = str(p.get("forked_from_id") or parent or p.get("id") or p.get("session_id") or path.stem)
        elif kind == "turn_context" and isinstance(p.get("model"), str):
            model, turn = p["model"], str(p.get("turn_id") or "")
        elif kind == "compacted":
            pending = Compaction(auto=p.get("trigger") != "manual")
        elif kind == "token_usage_record":
            # Modern Codex writes this alongside token_count, in either order.
            # Use it for identity only, never as a second source of charges.
            total = _total(p.get("thread_token_usage"))
            if total and isinstance(p.get("response_id"), str) and p["response_id"]:
                responses[total] = p["response_id"]
        elif kind == "event_msg" and p.get("type") == "token_count":
            info = p.get("info")
            if not isinstance(info, dict):
                continue
            step = _step(info.get("last_token_usage"), model, _local_day(stamp))
            if step is None:
                continue
            total = _total(info.get("total_token_usage"))
            key = total or (stamp, step.prompt, step.read, step.write_5m, step.out)
            if key in requests:
                continue
            # A copied turn may be written at a different time. Without a turn
            # ID, scope the original timestamp to the session and its forks.
            origin = turn or f"{stream.session}:{stamp}"
            step.id = f"{origin}:{key}"
            if p.get("response_id"):
                responses[key] = str(p["response_id"])
            step.compacted, pending = pending, None
            requests[key] = step
        elif (kind == "event_msg" and p.get("type") == "user_message") or (
            kind == "response_item" and p.get("type") == "message" and p.get("role") == "user"
        ):
            if not stream.subagent and (text := _prompt(p)):
                prompts = events if kind == "event_msg" else messages
                origin = turn or f"{stream.session}:{stamp}"
                key = p.get("id") or p.get("client_id") or f"{origin}:{hash(text)}"
                prompts[f"prompt:{key}"] = _local_day(stamp)

    local = set()
    for key, step in requests.items():
        # A fork can omit the original token_usage_record. Remember both
        # identities so either file can be read first.
        if response := responses.get(key):
            fallback = step.id
            step.id = ids.setdefault(response, fallback if fallback in seen else response)
            ids[fallback] = step.id
        else:
            step.id = ids.get(step.id, step.id)
        if step.id in local:
            continue
        local.add(step.id)
        step.copied = step.id in seen
        stream.session = seen.setdefault(step.id, stream.session)
        step.counted = not step.copied and step.day >= since
        if step.model in CODEX_PRICES:
            stream.steps.append(step)
        elif step.counted:
            unknown[step.model or "unknown"] += 1
    for key, day in (events or messages).items():
        if key not in seen and day >= since:
            stream.prompts[day] = stream.prompts.get(day, 0) + 1
            seen[key] = stream.session
    return stream


def read_codex_ledger(home: Path | None = None, since: str = "") -> Ledger:
    """One step per priced request. Keep earlier and copied steps for replay."""
    ledger = Ledger()
    seen: dict[str, str] = {}
    ids: dict[str, str] = {}
    # os.walk skips unreadable directories without losing their siblings.
    paths = (
        Path(root) / name
        for root, _, files in os.walk(_home(home) / "sessions")
        for name in files if name.endswith(".jsonl")
    )
    for path in sorted(paths):
        try:
            stream = _read_file(path, since, seen, ids, ledger.unknown)
        except OSError:
            continue
        if any(s.counted for s in stream.steps):
            ledger.streams.append(stream)
    return ledger
