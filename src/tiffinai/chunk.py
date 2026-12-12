"""Chunks: small markdown files with frontmatter, one rule or idea each."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .project import CORE_FILE
from .text import estimate_tokens

TYPES = ("rule", "concept", "procedure", "reference")
PRIORITIES = ("must", "should", "info")
SCOPES = ("path", "global")
ENFORCE_KINDS = ("grep", "lint", "script")
PRIORITY_RANK = {"must": 0, "should": 1, "info": 2}


@dataclass
class Chunk:
    id: str
    body: str
    source: str  # path relative to the project root
    description: str = ""
    type: str = "rule"
    scope: str = "path"
    priority: str = "should"
    tags: list[str] = field(default_factory=list)
    paths: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)
    enforce: dict[str, Any] | None = None
    why: str = ""
    visibility: str = "public"
    generated: bool = False

    @property
    def tokens(self) -> int:
        return estimate_tokens(self.render())

    @property
    def enforced(self) -> bool:
        return bool(self.enforce)

    def summary(self) -> str:
        first_line = self.body.strip().splitlines()[0][:100] if self.body.strip() else ""
        return f"{self.id}: {self.description or first_line}"

    def render(self) -> str:
        """The text an agent sees for this chunk."""
        text = self.body.strip()
        if self.why:
            text += f"\nWhy: {self.why.strip()}"
        return text

    def to_dict(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Chunk":
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


class ChunkError(ValueError):
    pass


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [v.strip() for v in value.split(",") if v.strip()]
    return [str(v) for v in value]


def split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    text = text.lstrip("﻿")
    if not text.startswith("---"):
        return {}, text
    import yaml  # here, because the hooks load this module on every edit and read no YAML

    lines = text.splitlines()
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            meta = yaml.safe_load("\n".join(lines[1:i])) or {}
            if not isinstance(meta, dict):
                raise ChunkError("frontmatter must be a mapping")
            return meta, "\n".join(lines[i + 1 :]).strip("\n")
    raise ChunkError("frontmatter has no closing ---")


def parse_chunk(path: Path, root: Path) -> Chunk:
    meta, body = split_frontmatter(path.read_text(encoding="utf-8"))
    rel = path.relative_to(root).as_posix()
    enforce = meta.get("enforce")
    if enforce is not None and not isinstance(enforce, dict):
        raise ChunkError(f"{rel}: enforce must be a mapping")
    return Chunk(
        id=str(meta.get("id") or path.stem),
        body=body,
        source=rel,
        description=str(meta.get("description") or ""),
        type=str(meta.get("type") or "rule"),
        scope=str(meta.get("scope") or ("path" if meta.get("paths") else "global")),
        priority=str(meta.get("priority") or "should"),
        tags=_as_list(meta.get("tags")),
        paths=_as_list(meta.get("paths")),
        links=_as_list(meta.get("links")),
        enforce=enforce,
        why=str(meta.get("why") or ""),
        visibility=str(meta.get("visibility") or "public"),
        generated=bool(meta.get("generated") or False),
    )


def load_chunks(context_dir: Path, root: Path) -> tuple[list[Chunk], list[str]]:
    """Load every chunk under ``context_dir``. Returns chunks and parse errors.

    Skipped: core.md (sent separately) and files whose names start with ``_``, which are examples
    or drafts and never reach the agent until renamed.
    """
    chunks: list[Chunk] = []
    errors: list[str] = []
    if not context_dir.exists():
        return chunks, errors
    import yaml

    for path in sorted(context_dir.rglob("*.md")):
        if (path.name == CORE_FILE and path.parent == context_dir) or path.name.startswith("_"):
            continue
        try:
            chunks.append(parse_chunk(path, root))
        except (ChunkError, yaml.YAMLError) as exc:
            errors.append(f"{path.relative_to(root).as_posix()}: {exc}")
    return chunks, errors
