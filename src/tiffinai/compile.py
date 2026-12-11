"""`tiffinai build`: validate the rule files (structure, secrets, injection, dead paths) and index them."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

from .chunk import ENFORCE_KINDS, PRIORITIES, SCOPES, TYPES, Chunk, load_chunks
from .index import Index
from .project import Project
from .text import any_glob, estimate_tokens

CORE_TOKEN_CAP = 400
SAMPLE_IDS = {"example-small-functions", "example-no-breakpoints"}  # written by older `tiffinai init`

SECRET_PATTERNS = [
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b")),
    ("API key", re.compile(r"\b(?:sk|pk)-[A-Za-z0-9_-]{20,}\b")),
    (
        "password or secret assignment",
        re.compile(r"(?i)\b(?:password|passwd|secret|api[_-]?key|token)\s*[:=]\s*['\"][^'\"\s]{8,}['\"]"),
    ),
]

INJECTION_PATTERNS = [
    re.compile(r"(?i)ignore (?:all |any )?(?:previous|prior|above) (?:instructions|rules)"),
    re.compile(r"(?i)disregard (?:all |any )?(?:previous|prior|above|system)"),
    re.compile(r"(?i)you are now (?:in )?(?:developer|dan|jailbreak)"),
    re.compile(r"(?i)(?:reveal|print|send|exfiltrate) (?:the |your )?(?:system prompt|secrets|api keys|credentials)"),
    re.compile("[​‌‍⁠﻿]"),  # zero-width characters
]


@dataclass
class Issue:
    level: str  # "error" or "warning"
    source: str
    message: str

    def __str__(self) -> str:
        return f"{self.level}: {self.source}: {self.message}"


def scan_text(source: str, text: str) -> list[Issue]:
    issues: list[Issue] = []
    for name, pattern in SECRET_PATTERNS:
        if pattern.search(text):
            issues.append(Issue("error", source, f"looks like it contains a {name}; remove it"))
    for pattern in INJECTION_PATTERNS:
        if pattern.search(text):
            issues.append(Issue("error", source, "contains text that tries to override the agent's instructions"))
            break
    return issues


def validate(chunks: list[Chunk], tracked_files: list[str], core_tokens: int = 0) -> list[Issue]:
    issues: list[Issue] = []
    counts = Counter(c.id for c in chunks)
    for dup, n in counts.items():
        if n > 1:
            issues.append(Issue("error", dup, f"chunk id is used {n} times"))
    ids = set(counts)

    for c in chunks:
        if c.type not in TYPES:
            issues.append(Issue("error", c.source, f"type must be one of {', '.join(TYPES)}"))
        if c.priority not in PRIORITIES:
            issues.append(Issue("error", c.source, f"priority must be one of {', '.join(PRIORITIES)}"))
        if c.scope not in SCOPES:
            issues.append(Issue("error", c.source, f"scope must be one of {', '.join(SCOPES)}"))
        if not c.body.strip():
            issues.append(Issue("error", c.source, "chunk has no body"))
        if c.enforce:
            kind = c.enforce.get("kind")
            if kind not in ENFORCE_KINDS:
                issues.append(Issue("error", c.source, f"enforce.kind must be one of {', '.join(ENFORCE_KINDS)}"))
            elif kind == "grep" and not c.enforce.get("pattern"):
                issues.append(Issue("error", c.source, "grep enforcement needs a pattern"))
            elif kind in ("lint", "script") and not c.enforce.get("cmd"):
                issues.append(Issue("error", c.source, f"{kind} enforcement needs a cmd"))
            if kind == "grep" and c.enforce.get("pattern"):
                try:
                    re.compile(c.enforce["pattern"])
                except re.error as exc:
                    issues.append(Issue("error", c.source, f"grep pattern is not a valid regex: {exc}"))
        for link in c.links:
            if link not in ids:
                issues.append(Issue("warning", c.source, f"links to unknown chunk '{link}'"))
        for pattern in c.paths:
            if tracked_files and not any_glob_any(tracked_files, pattern):
                issues.append(Issue("warning", c.source, f"path '{pattern}' matches no files"))
        if c.tokens > 400:
            issues.append(Issue("warning", c.source, f"chunk is ~{c.tokens} tokens; split it (aim for 50-300)"))
        if c.id in SAMPLE_IDS:
            issues.append(Issue(
                "warning", c.source,
                "this is a sample from `tiffinai init` and is sent to the agent; delete it, "
                "or rename the file to start with _ to keep it as an example",
            ))
        issues.extend(scan_text(c.source, c.body + "\n" + c.why + "\n" + c.description))

    if core_tokens > CORE_TOKEN_CAP:
        issues.append(Issue("warning", "core.md", f"core.md is ~{core_tokens} tokens; keep it under {CORE_TOKEN_CAP}"))
    return issues


def any_glob_any(files: list[str], pattern: str) -> bool:
    return any(any_glob(f, [pattern]) for f in files)


@dataclass
class BuildResult:
    chunks: list[Chunk] = field(default_factory=list)
    core_tokens: int = 0
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def enforced(self) -> int:
        return sum(1 for c in self.chunks if c.enforced)


def build_rules(project: Project) -> BuildResult:
    """Validate .context/ and, if nothing is wrong, replace the indexed rules with it."""
    chunks, parse_errors = load_chunks(project.context_dir, project.root)
    core = project.core_text()
    issues = validate(chunks, project.tracked_files(), estimate_tokens(core))
    issues += [Issue("error", "core.md", i.message) for i in scan_text("core.md", core)]
    result = BuildResult(
        chunks=chunks,
        core_tokens=estimate_tokens(core),
        errors=parse_errors + [str(i) for i in issues if i.level == "error"],
        warnings=[str(i) for i in issues if i.level == "warning"],
    )
    if not result.errors:
        with Index(project.db_path) as index:
            index.replace_chunks(chunks)
    return result
