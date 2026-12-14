"""Source fingerprints carried with imported text through clones and branch switches."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

MARKER = re.compile(r"(?m)^(?:#|<!--) Tiffin import: (\{[^\n]*\})(?: -->)?\n")


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def marker(data: dict) -> str:
    # A path cannot terminate the Markdown comment.
    return json.dumps(data, sort_keys=True).replace(">", r"\u003e")


def unpack(text: str) -> tuple[str, dict[str, str], str]:
    """The original text, the recorded source hashes, and the hash of an imported core."""
    match = MARKER.search(text)
    if not match:
        return text, {}, ""
    try:
        data = json.loads(match[1])
        sources = data["sources"]
        if isinstance(sources, dict) and all(
            isinstance(checksum, str) and re.fullmatch(r"[0-9a-f]{64}", checksum) for checksum in sources.values()
        ):
            return text[:match.start()] + text[match.end():], sources, str(data.get("core", ""))
    except (ValueError, KeyError):
        pass
    return text, {}, ""


def source_digest(root: Path, rel: str) -> str | None:
    path = root / rel
    try:
        if path.is_absolute() and path.resolve() == path and path.is_relative_to(root) and path.is_file():
            return digest(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError, RuntimeError):
        pass
    return None
