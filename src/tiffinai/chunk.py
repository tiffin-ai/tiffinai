"""Chunks: small markdown files with frontmatter, one rule or idea each."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Any

from .project import CONTEXT_DIR, CORE_FILE, files_at
from .text import estimate_tokens

TYPES = ("rule", "concept", "procedure", "reference")
PRIORITIES = ("must", "should", "info")
SCOPES = ("path", "global")
ENFORCE_KINDS = ("grep", "lint", "script", "change")
COMMAND_KINDS = ("lint", "script")  # these run something on the computer, so they need approval first
MODES = ("block", "trial")
WHOLE_KINDS = ("change",)  # judged on the change as a whole, never on one file of it
PRIORITY_RANK = {"must": 0, "should": 1, "info": 2}
AGENTS = ("claude", "codex")
TOOLS = "tools"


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
    # Read from an agent's own instruction files: only for those that don't read the files themselves, and "tools"
    # (MCP and the commands). Empty for rules in .context/, which are for everyone.
    agents: list[str] = field(default_factory=list)
    # The paths for an agent that needs it in fewer folders than ``paths`` says: it reads the same rule by itself in the others.
    agent_paths: dict[str, list[str]] = field(default_factory=dict)
    # Who answers for the rule, and by when (YYYY-MM-DD) someone should look at it again. None when not given;
    # otherwise as written, which `tiffinai build` checks.
    owner: Any = None
    review_by: Any = None

    def for_agent(self, agent: str | None) -> bool:
        return not self.agents or (agent or TOOLS) in self.agents

    @property
    def tokens(self) -> int:
        return estimate_tokens(self.render())

    @property
    def enforced(self) -> bool:
        return bool(self.enforce)

    @property
    def command(self) -> str:
        """What the rule's check runs on the computer, or "" for a check that only reads."""
        enforce = self.enforce or {}
        return str(enforce.get("cmd") or "") if enforce.get("kind") in COMMAND_KINDS else ""

    @property
    def kind(self) -> str:
        return str((self.enforce or {}).get("kind") or "")

    @property
    def requires(self) -> list[str]:
        """For a `change` rule: what else must change when its files do."""
        wanted = (self.enforce or {}).get("require")
        return [wanted] if isinstance(wanted, str) else [str(w) for w in wanted or [] if isinstance(w, str)]

    @property
    def trial(self) -> bool:
        """On trial: it says what it finds, and stops nobody."""
        return str((self.enforce or {}).get("mode") or "block") == "trial"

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


def chunks_for(chunks: Iterable[Chunk], agent: str | None) -> list[Chunk]:
    """The rules for an agent, or for MCP and the commands (None), each with the paths where that one needs it."""
    return [replace(c, paths=c.agent_paths[agent]) if agent in c.agent_paths else c for c in chunks if c.for_agent(agent)]


class ChunkError(ValueError):
    pass


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [v.strip() for v in value.split(",") if v.strip()]
    return [str(v) for v in value]


@lru_cache(maxsize=1)
def _loader() -> type:
    """YAML's safe loader, but a date stays the text it was written as: `review_by: 2026-02-30` is then a
    date `tiffinai build` can say is wrong, rather than a parse error that can't say where."""
    import yaml

    class Loader(yaml.SafeLoader):
        pass

    Loader.yaml_implicit_resolvers = {
        first: [(tag, rx) for tag, rx in resolvers if tag != "tag:yaml.org,2002:timestamp"]
        for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }
    return Loader


def split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    text = text.lstrip("﻿")
    if not text.startswith("---"):
        return {}, text
    import yaml  # here, because the hooks load this module on every edit and read no YAML

    lines = text.splitlines()
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            meta = yaml.load("\n".join(lines[1:i]), Loader=_loader())  # noqa: S506 - a safe loader
            if meta is None:
                meta = {}
            if not isinstance(meta, dict):
                raise ChunkError("frontmatter must be a mapping")
            return meta, "\n".join(lines[i + 1 :]).strip("\n")
    raise ChunkError("frontmatter has no closing ---")


def parse_chunk(path: Path, root: Path) -> Chunk:
    return parse_text(path.read_text(encoding="utf-8"), path.relative_to(root).as_posix())


def parse_text(text: str, rel: str) -> Chunk:
    meta, body = split_frontmatter(text)
    enforce = meta.get("enforce")
    if enforce is not None and not isinstance(enforce, dict):
        raise ChunkError(f"{rel}: enforce must be a mapping")
    return Chunk(
        id=str(meta.get("id") or PurePosixPath(rel).stem),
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
        owner=_given(meta, "owner"),
        review_by=_given(meta, "review_by"),
    )


def _given(meta: dict[str, Any], key: str) -> Any:
    """None when the key is not there; otherwise what was written, text trimmed, for `tiffinai build` to judge."""
    if key not in meta:
        return None
    value = meta[key]
    if value is None:
        return ""
    return value.strip() if isinstance(value, str) else value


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
        except (ChunkError, yaml.YAMLError, OSError, UnicodeDecodeError) as exc:
            errors.append(f"{path.relative_to(root).as_posix()}: {exc}")
    return chunks, errors


def load_chunks_at(root: Path, rev: str) -> tuple[list[Chunk], list[str]]:
    """The chunks as they were at ``rev``, whatever the files say now."""
    import yaml

    chunks: list[Chunk] = []
    errors: list[str] = []
    for rel, data in sorted(files_at(root, rev, CONTEXT_DIR).items()):
        name = PurePosixPath(rel).name
        if data is None or not rel.endswith(".md") or rel == f"{CONTEXT_DIR}/{CORE_FILE}" or name.startswith("_"):
            continue
        try:
            chunks.append(parse_text(data.decode("utf-8").replace("\r\n", "\n"), rel))
        except (ChunkError, yaml.YAMLError, UnicodeDecodeError) as exc:
            errors.append(f"{rel}: {exc}")
    return chunks, errors
