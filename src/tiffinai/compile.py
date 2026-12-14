"""`tiffinai build`: validate the rule files (structure, secrets, injection, dead paths) and index them."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from collections import Counter
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from . import provenance
from .approval import visible
from .chunk import PRIORITIES, SCOPES, TYPES, Chunk, parse_text
from .index import Index
from .project import CONTEXT_DIR, CORE_FILE, Project, files_at
from .text import any_glob, estimate_tokens

CORE_TOKEN_CAP = 400
CORE = f"{CONTEXT_DIR}/{CORE_FILE}"
RULE_DIGEST = "rule_files_v2"
RULE_CORE = "rule_core"
RULE_NOTICES = "rule_notices"
SEEN_NOTICES = "seen_rule_notices"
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
    if re.search(r"(?m)^(?:<{7}|>{7}) ", text):
        issues.append(Issue("error", source, "contains unresolved Git conflict markers"))
    for name, pattern in SECRET_PATTERNS:
        if pattern.search(text):
            issues.append(Issue("error", source, f"looks like it contains a {name}; remove it"))
    for pattern in INJECTION_PATTERNS:
        if pattern.search(text):
            issues.append(Issue("error", source, "contains text that tries to override the agent's instructions"))
            break
    return issues


def validate(chunks: list[Chunk], tracked_files: list[str], core_tokens: int = 0) -> list[Issue]:
    from .checks import rule_problems

    issues: list[Issue] = []
    counts = Counter(c.id for c in chunks)
    ids = set(counts)

    for c in chunks:
        if counts[c.id] > 1:
            issues.append(Issue("error", c.source, f"chunk id is used {counts[c.id]} times"))
        if c.type not in TYPES:
            issues.append(Issue("error", c.source, f"type must be one of {', '.join(TYPES)}"))
        if c.priority not in PRIORITIES:
            issues.append(Issue("error", c.source, f"priority must be one of {', '.join(PRIORITIES)}"))
        if c.scope not in SCOPES:
            issues.append(Issue("error", c.source, f"scope must be one of {', '.join(SCOPES)}"))
        if not c.body.strip():
            issues.append(Issue("error", c.source, "chunk has no body"))
        if c.enforce:
            issues += [Issue("error", c.source, problem) for problem in rule_problems(c)]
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
        text = [c.body, c.why, c.description, c.id, *c.tags, *c.paths, *c.links]
        # Not the pattern: it is sent to nobody, and a rule against secrets has to say what one looks like.
        text.extend(str(value) for name, value in (c.enforce or {}).items() if name != "pattern")
        issues.extend(scan_text(c.source, "\n".join(text)))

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
    rejected: dict[str, str] = field(default_factory=dict)
    core: str = ""
    imports: dict[str, set[str]] = field(default_factory=dict)

    @property
    def enforced(self) -> int:
        return sum(1 for c in self.chunks if c.enforced)


LINK_TAGS = (0xA000000C, 0xA0000003, 0xA000001D)  # a symbolic link, a junction, and a link made in WSL
PASTEABLE = re.compile(r"[\w./-]+")  # as part of a command: no spaces, quotes or anything a shell acts on


def _rule_name(rel: str) -> bool:
    name = PurePosixPath(rel).name
    return name.endswith(".md") and not name.startswith("_")


def _linked(info: os.stat_result) -> bool:
    """Links and junctions. Windows marks files kept in OneDrive in the same way, so it takes the tag to tell."""
    return stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", 0) in LINK_TAGS


def rule_files(project: Project) -> dict[str, bytes | None]:
    """The working tree's rule inputs. A None entry was unreadable or unsafe to open."""
    folder = project.context_dir
    try:
        info = folder.lstat()
    except FileNotFoundError:
        return {}
    except OSError:
        return {CONTEXT_DIR: None}
    if _linked(info) or not stat.S_ISDIR(info.st_mode):
        return {CONTEXT_DIR: None}

    files: dict[str, bytes | None] = {}

    def unreadable(error: OSError) -> None:
        files[Path(error.filename).relative_to(project.root).as_posix()] = None

    for parent, dirs, names in os.walk(folder, onerror=unreadable):
        base = Path(parent)
        for name in dirs[:]:
            path = base / name
            try:
                if not _linked(path.lstat()):
                    continue
            except OSError:
                pass
            dirs.remove(name)
            files[path.relative_to(project.root).as_posix()] = None
        for name in filter(_rule_name, names):
            path = base / name
            rel = path.relative_to(project.root).as_posix()
            try:
                info = path.lstat()
                files[rel] = path.read_bytes() if stat.S_ISREG(info.st_mode) and not _linked(info) else None
            except OSError:
                files[rel] = None
    return files


def _fingerprint(files: dict[str, bytes | None]) -> str:
    entries = [(name, None if data is None else hashlib.sha256(data).hexdigest()) for name, data in sorted(files.items())]
    return hashlib.sha256(json.dumps(entries).encode()).hexdigest()


def inspect_rules(
    files: dict[str, bytes | None], tracked: list[str] | None = None,
) -> BuildResult:
    """Validate each file in isolation. Reject every copy of an ambiguous ID."""
    import yaml

    result = BuildResult()
    chunks = []
    sources = {}
    issues = []
    for rel, data in sorted(files.items()):
        try:
            if data is None:
                issues.append(Issue("error", rel, "cannot read a regular file here (links are skipped)"))
                continue
            raw = data.decode("utf-8").replace("\r\n", "\n")
            if rel == CORE:
                raw = raw.removeprefix("\ufeff")
                if found := scan_text(rel, raw):  # other rule files are scanned in ``validate``
                    issues.extend(found)
                    continue
            body, hashes, _ = provenance.unpack(raw)
            sources[rel] = hashes
            if rel == CORE:
                result.core = body
            else:
                chunk = parse_text(body, rel)
                json.dumps(chunk.to_dict(), ensure_ascii=False).encode("utf-8")  # validate the index representation
                chunks.append(chunk)
        except UnicodeDecodeError:
            issues.append(Issue("error", rel, "file is not UTF-8"))
        except (ValueError, TypeError, AttributeError, RecursionError, yaml.YAMLError):
            # Parser exceptions can quote the offending text, including secrets.
            issues.append(Issue("error", rel, "invalid rule frontmatter"))

    result.core_tokens = estimate_tokens(result.core)
    issues.extend(validate(chunks, tracked or [], result.core_tokens))
    for issue in issues:
        if issue.level == "error":
            result.errors.append(str(issue))
            result.rejected.setdefault(issue.source, issue.message)
        else:
            result.warnings.append(str(issue))
    result.chunks = [c for c in chunks if c.source not in result.rejected]
    for rel, hashes in sources.items():
        if rel not in result.rejected:
            for source, checksum in hashes.items():
                result.imports.setdefault(source, set()).add(checksum)
    return result


def rules_at(project: Project, rev: str) -> BuildResult:
    return inspect_rules({
        rel: data for rel, data in files_at(project.root, rev, CONTEXT_DIR, include_links=True).items()
        if rel == CONTEXT_DIR or _rule_name(rel)
    })


def rejected_line(source: str, reason: str) -> str:
    return f"A rule could not be read, so it was not checked: {visible(source).replace(chr(10), ' ')} ({reason})."


def import_notices(project: Project, imports: Mapping[str, Collection[str]]) -> list[str]:
    return [
        f"Imported source changed or is missing: {visible(rel).replace(chr(10), ' ')}. "
        f"`tiffinai import --force -- {rel if PASTEABLE.fullmatch(rel) else '<source>'}` imports it again and replaces your edits "
        "to its rules. Add `--dry-run` to look first."
        for rel, hashes in imports.items() if set(hashes) != {provenance.source_digest(project.root, rel)}
    ]


def _write_rules(index: Index, files: dict[str, bytes | None], result: BuildResult) -> None:
    index.replace_chunks(result.chunks, {
        RULE_DIGEST: _fingerprint(files),
        RULE_CORE: result.core,
        RULE_NOTICES: json.dumps({
            "rejected": [rejected_line(src, why) for src, why in result.rejected.items()],
            "imports": {src: sorted(hashes) for src, hashes in result.imports.items()},
            "rules": [PurePosixPath(src).stem for src in result.rejected if src != CORE],
        }),
    })


def refresh_rules(project: Project, index: Index) -> None:
    """Rebuild from the live files only when their names or bytes change."""
    if index.get_meta(RULE_DIGEST) == _fingerprint(rule_files(project)):
        return
    with index.db:
        index.db.execute("BEGIN IMMEDIATE")
        # Another hook may have indexed this edit while we waited for the writer.
        files = rule_files(project)
        if index.get_meta(RULE_DIGEST) != _fingerprint(files):
            _write_rules(index, files, inspect_rules(files))


def rejected_rules(index: Index) -> list[str]:
    """Names for the rules that were left out. A broken file can't say its id, so it goes by its own name."""
    return json.loads(index.get_meta(RULE_NOTICES) or "{}").get("rules", [])


def forget_notices(project: Project) -> None:
    """What was just given out did not arrive, so say it again."""
    with Index(project.db_path) as index:
        index.set_meta(SEEN_NOTICES, "[]")


def for_agent(notices: str) -> str:
    """An agent could take a command it is shown for something to do."""
    return f"About this project's rule files. Tell the user, and change nothing there unless they ask:\n{notices}" if notices else ""


def rule_notices(project: Project, index: Index, limit: int | None = None) -> str:
    """Say each active problem once per checkout, even with concurrent hooks or MCP calls."""
    def active() -> list[str]:
        data = json.loads(index.get_meta(RULE_NOTICES) or "{}")
        return data.get("rejected", []) + import_notices(project, data.get("imports", {}))

    seen = json.loads(index.get_meta(SEEN_NOTICES) or "[]")
    if active() == seen:
        return ""
    with index.db:
        index.db.execute("BEGIN IMMEDIATE")
        seen = json.loads(index.get_meta(SEEN_NOTICES) or "[]")
        current = active()
        if current != seen:
            index.set_meta(SEEN_NOTICES, json.dumps(current))
    new = [note for note in current if note not in seen]
    text = "\n".join(new)
    if limit is not None and len(text) > limit:
        more = f"See all {len(current)} rule and import notices with `tiffinai build`."
        text = text[:limit - len(more) - 1].rpartition("\n")[0]
        return "\n".join(part for part in (text, more) if part)
    return text


def build_rules(project: Project) -> BuildResult:
    """Validate .context/ and manually rebuild the rule index, including after repair."""
    files = rule_files(project)
    tracked = project.tracked_files()
    result = inspect_rules(files, tracked)
    if not result.errors:
        with Index(project.db_path) as index, index.db:
            index.db.execute("BEGIN IMMEDIATE")
            current = rule_files(project)
            if current != files:
                files = current
                result = inspect_rules(files, tracked)
            if not result.errors:
                _write_rules(index, files, result)
    result.warnings += import_notices(project, result.imports)
    return result
