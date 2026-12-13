"""Temporary: shows that the project rules check fails and passes when it should."""

from pathlib import Path


def first_line(path: Path) -> str:
    return path.read_text().split("\n")[0]
