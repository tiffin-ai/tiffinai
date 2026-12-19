"""Timings of one hook or command, for `tiffinai labs profile`. Off unless TIFFINAI_PROFILE names a file.

When on, the process appends one JSON line to that file as it exits: how long it ran from here, and for each
named step how often it ran and for how long, plus counts such as git processes and SQLite statements. Only
the names of steps: never a prompt, a path, rule text or a command line. When off, each call is one check of
a flag.
"""

from __future__ import annotations

import os
import time

TARGET = os.environ.get("TIFFINAI_PROFILE", "")
ON = bool(TARGET)
_START = time.perf_counter()
_steps: dict[str, list[float]] = {}  # name -> [times run, seconds]
_counts: dict[str, int] = {}


class _Step:
    __slots__ = ("name", "began")

    def __init__(self, name: str):
        self.name = name

    def __enter__(self) -> None:
        self.began = time.perf_counter()

    def __exit__(self, *exc: object) -> None:
        entry = _steps.setdefault(self.name, [0, 0.0])
        entry[0] += 1
        entry[1] += time.perf_counter() - self.began


class _Nothing:
    __slots__ = ()

    def __enter__(self) -> None:
        return None

    def __exit__(self, *exc: object) -> None:
        return None


_NOTHING = _Nothing()


def step(name: str):
    """``with step("refresh rules"):`` times what it holds, when profiling is on."""
    return _Step(name) if ON else _NOTHING


def count(name: str, n: int = 1) -> None:
    if ON:
        _counts[name] = _counts.get(name, 0) + n


def record() -> dict:
    return {
        "seconds": time.perf_counter() - _START,
        "steps": {name: {"runs": int(runs), "seconds": secs} for name, (runs, secs) in _steps.items()},
        "counts": dict(_counts),
    }


def _write() -> None:
    try:
        import json

        with open(TARGET, "a", encoding="utf-8") as f:
            f.write(json.dumps(record()) + "\n")
    except Exception:  # noqa: BLE001 - a timing must never break the hook it times
        pass


if ON:
    import atexit

    atexit.register(_write)
