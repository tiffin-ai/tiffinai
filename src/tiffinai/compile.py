"""`tiffinai build`: validate the rule files (structure, secrets, injection, dead paths) and index them."""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
import sqlite3
import stat
from collections import Counter
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path, PurePosixPath

from . import provenance
from .approval import visible
from .chunk import PRIORITIES, SCOPES, TYPES, Chunk, parse_text
from .index import Index
from .project import CONTEXT_DIR, CORE_FILE, Project, files_at
from .text import any_glob, estimate_tokens

CORE_TOKEN_CAP = 400
CORE = f"{CONTEXT_DIR}/{CORE_FILE}"
RULE_DIGEST = "rule_files_v8"  # v8: a rule that several folders have goes to each of them, and a link written as text is no link
RULE_CORE = "rule_core"
RULE_AGENT_CORES = "rule_agent_cores"
LISTING = "auto_import_listing"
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
    from .checks import read_fix, rule_problems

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
        issues += [Issue("warning", c.source, problem) for _name, problem in field_problems(c)]
        if c.enforce:
            issues += [Issue("error", c.source, problem) for problem in rule_problems(c)]
            if problem := read_fix(c)[1]:
                issues.append(Issue("warning", c.source, f"enforce.fix is ignored; the check still runs: {problem}"))
        for link in c.links:
            if link not in ids:
                issues.append(Issue("warning", c.source, f"links to unknown chunk '{link}'"))
        issues += [Issue("warning", c.source, problem) for problem in path_problems(c, tracked_files)]
        if c.tokens > 400:
            issues.append(Issue("warning", c.source, f"chunk is ~{c.tokens} tokens; split it (aim for 50-300)"))
        if c.id in SAMPLE_IDS:
            issues.append(Issue(
                "warning", c.source,
                "this is a sample from `tiffinai init` and is sent to the agent; delete it, "
                "or rename the file to start with _ to keep it as an example",
            ))
        text = [c.body, c.why, c.description, c.id, *c.tags, *c.paths, *c.links, str(c.owner or "")]
        # Not the pattern: it is sent to nobody, and a rule against secrets has to say what one looks like.
        text.extend(str(value) for name, value in (c.enforce or {}).items() if name != "pattern")
        issues.extend(scan_text(c.source, "\n".join(text)))

    if core_tokens > CORE_TOKEN_CAP:
        issues.append(Issue("warning", "core.md", f"core.md is ~{core_tokens} tokens; keep it under {CORE_TOKEN_CAP}"))
    return issues


def _shown(value: object) -> str:
    text = json.dumps(value, ensure_ascii=False, default=str)
    return visible(text if len(text) <= 60 else text[:57] + "...")


def field_problems(chunk: Chunk) -> list[tuple[str, str]]:
    """(field, what is wrong) for an owner or review_by that can't be used. They only remind people, so a bad
    one is ignored and the rule still works."""
    problems = []
    if chunk.owner is not None and not (isinstance(chunk.owner, str) and chunk.owner):
        problems.append(("owner", f'owner {_shown(chunk.owner)} is not a name, such as "@ana" or a team, so it is ignored'))
    if chunk.review_by is not None and review_date(chunk.review_by) is None:
        problems.append(("review_by", f"review_by {_shown(chunk.review_by)} is not a real date, written YYYY-MM-DD "
                         "such as 2027-06-30, so it is ignored"))
    return problems


def _parse_rule(body: str, rel: str) -> tuple[Chunk, list[tuple[str, str]]]:
    """A rule, and the fields that had to be left out to read it: YAML can't read `owner: @ana` unquoted, and
    that shouldn't cost the rule its check."""
    import yaml

    try:
        return parse_text(body, rel), []
    except (ValueError, yaml.YAMLError):
        head, sep, rest = body.partition("\n---")
        dropped = [(m[1], m[2].strip()) for m in UNQUOTED_FIELD.finditer(head)]
        if not dropped:
            raise
        chunk = parse_text(UNQUOTED_FIELD.sub("", head) + sep + rest, rel)  # still broken: the caller says so
        return chunk, [
            (name, f'{name}: {visible(value[:60])} could not be read: a value that starts with @ needs quotes, such as owner: "@ana"; '
             "it is ignored")
            for name, value in dropped
        ]


def review_date(value: object) -> date | None:
    """A rule's review_by as a date, or None if it isn't one written YYYY-MM-DD."""
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def path_problems(chunk: Chunk, tracked: list[str]) -> list[str]:
    """Which of a rule's paths match nothing. In a big project with many rules this is most of a build's work."""
    if not tracked:
        return []
    return [
        *(f"path '{p}' matches no files" for p in chunk.paths if not any_glob_any(tracked, p)),
        *(f"require '{p}' matches no files yet" for p in (chunk.requires if chunk.kind == "change" else []) if not any_glob_any(tracked, p)),
    ]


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
    import_warnings: list[str] = field(default_factory=list)
    agent_cores: dict[str, str] = field(default_factory=dict)  # core.md with what each agent doesn't read by itself
    ignored: list[dict] = field(default_factory=list)  # a rule's owner or review_by that can't be used: id, source, field, problem

    @property
    def enforced(self) -> int:
        return sum(1 for c in self.chunks if c.enforced)


LINK_TAGS = (0xA000000C, 0xA0000003, 0xA000001D)  # a symbolic link, a junction, and a link made in WSL
UNQUOTED_AT = re.compile(r"(?m)^[\w-]+:[ \t]*@")  # YAML keeps @ for itself, so `owner: @ana` can't be read
UNQUOTED_FIELD = re.compile(r"(?m)^(owner|review_by):[ \t]*(@.*)$\n?")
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
    unreadable: list[tuple[Chunk, str, str]] = []  # fields left out to read a rule at all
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
                chunk, dropped = _parse_rule(body, rel)
                json.dumps(chunk.to_dict(), ensure_ascii=False).encode("utf-8")  # validate the index representation
                chunks.append(chunk)
                unreadable += [(chunk, name, problem) for name, problem in dropped]
        except UnicodeDecodeError:
            issues.append(Issue("error", rel, "file is not UTF-8"))
        except (ValueError, TypeError, AttributeError, RecursionError, yaml.YAMLError):
            # Parser exceptions can quote the offending text, including secrets.
            hint = ' (a value that starts with @ needs quotes, such as owner: "@ana")' if UNQUOTED_AT.search(raw.split("\n---", 1)[0]) else ""
            issues.append(Issue("error", rel, f"invalid rule frontmatter{hint}"))

    result.core_tokens = estimate_tokens(result.core)
    issues.extend(validate(chunks, tracked or [], result.core_tokens))
    ignored = [(c, name, problem) for c in chunks for name, problem in field_problems(c)] + unreadable
    issues += [Issue("warning", c.source, problem) for c, _name, problem in unreadable]
    for issue in issues:
        if issue.level == "error":
            result.errors.append(str(issue))
            result.rejected.setdefault(issue.source, issue.message)
        else:
            result.warnings.append(str(issue))
    result.chunks = [c for c in chunks if c.source not in result.rejected]
    for c, name, problem in ignored:
        setattr(c, name, None)
        if c.source not in result.rejected:
            result.ignored.append({"id": c.id, "source": c.source, "field": name, "problem": problem})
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


@dataclass
class _Inputs:
    rules: dict[str, bytes | None]
    sources: dict[str, bytes | None] = field(default_factory=dict)
    tracked: list[str] | None = None  # the project's files, when they had to be listed
    listed: str = ""  # a fingerprint of that list
    links: dict[str, str] = field(default_factory=dict)  # instruction files that are links to others in the project
    private: set[str] = field(default_factory=set)  # sources that only tell what Claude Code reads: their text goes nowhere

    def digest(self) -> str:
        if not self.sources and not self.links:
            return _fingerprint(self.rules)
        return provenance.digest(json.dumps([_fingerprint(self.rules), _fingerprint(self.sources), self.listed, sorted(self.links.items())]))


def _git_dir(root: Path) -> Path | None:
    """The folder that holds this checkout's git index: .git itself, or for a worktree or submodule the folder
    its .git file names. None where that can't be told."""
    if "GIT_DIR" in os.environ:
        return None
    git = root / ".git"
    if git.is_dir():
        return git
    try:
        first = git.read_text(encoding="utf-8", errors="replace").splitlines()[0]
    except (OSError, IndexError):
        return None
    if not first.startswith("gitdir:"):
        return None
    folder = Path(first.removeprefix("gitdir:").strip())
    folder = folder if folder.is_absolute() else root / folder
    return folder if folder.is_dir() else None


def _listing_stamp(project: Project) -> list[int] | None:
    """What changes when instruction files may have come or gone: git's index, what it ignores, and the folders where
    they are kept. None where that can't be told."""
    git_dir = _git_dir(project.root)
    if git_dir is None:
        return None
    stamp = []
    root = project.root
    for path in (git_dir / "index", root / ".gitignore", root, root / ".claude" / "rules", root / ".cursor" / "rules"):
        try:
            stamp.append(path.stat().st_mtime_ns)
        except FileNotFoundError:
            stamp.append(0)
        except OSError:
            return None
    return stamp


def _inputs(project: Project, index: Index | None = None, remember: bool = True) -> _Inputs:
    """The rule files, and the instruction files to import. With ``index``, which instruction files there are is
    taken from the last time, if nothing says they changed: listing the project's files takes git a while, and
    each hook would wait for it."""
    from .settings import auto_import_enabled

    inputs = _Inputs(rule_files(project))
    if CONTEXT_DIR in inputs.rules or not auto_import_enabled(project):
        return inputs
    stamp = _listing_stamp(project) if index is not None else None
    saved = json.loads(index.get_meta(LISTING) or "{}") if stamp else {}
    if stamp and saved.get("stamp") == stamp and "beside" in saved:
        names, inputs.listed, beside = saved["sources"], saved["listed"], saved["beside"]
    else:
        from .importer import claude_files_for, find_sources
        from .profiling import count, step

        count("instruction files listed")
        with step("list instruction files"):
            inputs.tracked = project.tracked_files()
            names, inputs.listed = find_sources(project, inputs.tracked), provenance.digest("\n".join(inputs.tracked))
        beside = sorted({f for rel in names if PurePosixPath(rel).name == "AGENTS.md" for f in claude_files_for(rel)}.difference(names))
        if stamp and remember:
            try:
                index.set_meta(LISTING, json.dumps({"stamp": stamp, "sources": names, "listed": inputs.listed, "beside": beside}))
            except sqlite3.Error:
                pass  # it is only to save time
    # Git may not list a CLAUDE.md, and CLAUDE.local.md is personal. Claude Code reads them, and then not AGENTS.md.
    inputs.private = {rel for rel in beside if os.path.lexists(project.root / rel)}
    for rel in [*names, *sorted(inputs.private)]:
        path = project.root / rel
        try:
            if (target := _link_in(project, path)) is not None:
                inputs.links[rel] = target
            elif not path.is_relative_to(project.root) or path.resolve() != path or _linked(path.lstat()):
                inputs.sources[rel] = None
            elif path.is_file():
                inputs.sources[rel] = path.read_bytes()
        except FileNotFoundError:
            continue  # a tracked source may have been deleted in the working tree
        except (OSError, RuntimeError, ValueError):
            inputs.sources[rel] = None
    return inputs


def _link_in(project: Project, path: Path) -> str | None:
    """Where a link to another file of the project points, as Claude Code would follow it."""
    try:
        if not _linked(path.lstat()):
            return None
        target = path.resolve()
        return target.relative_to(project.root).as_posix() if target.is_file() and target.is_relative_to(project.root) else None
    except (OSError, RuntimeError, ValueError):
        return None


def _inspect_inputs(project: Project, inputs: _Inputs, tracked: list[str] | None = None) -> BuildResult:
    result = _gather(project, inputs, tracked)
    if unfilled(result.core):
        result.core, result.core_tokens = "", 0
    result.agent_cores = {agent: "" if unfilled(core) else core for agent, core in result.agent_cores.items()}
    return result


def unfilled(core: str) -> bool:
    """core.md is still the template `init` wrote: its "(fill in, e.g. Python 3.12 ...)" would only mislead an agent."""
    from .scaffold import CORE_TEMPLATE

    return bool(core.strip()) and core.replace("\r\n", "\n").strip() == CORE_TEMPLATE.strip()


def _gather(project: Project, inputs: _Inputs, tracked: list[str] | None = None) -> BuildResult:
    result = inspect_rules(inputs.rules, tracked)
    if not inputs.sources:
        return result
    from .importer import plan_import

    def warn(source: str, reason: str) -> None:
        safe = visible(source).replace(chr(10), " ")
        result.import_warnings.append(f"Automatic import skipped {safe} ({reason}).")

    texts: dict[str, str] = {}  # every instruction file there is, to know what each agent reads by itself
    sources: dict[str, str] = {}  # those to take rules from
    for rel, raw in inputs.sources.items():
        mine = rel not in result.imports and rel not in inputs.private  # an explicit import owns its source, a private one is only yours
        texts[rel] = ""  # one that can't be read is there all the same
        if raw is None:
            if mine:
                warn(rel, "cannot read a regular file here")
            continue
        try:
            text = raw.decode("utf-8-sig").replace("\r\n", "\n")
        except UnicodeDecodeError:
            texts[rel] = raw.decode("utf-8", errors="replace")  # what it includes can still be told
            if mine:
                warn(rel, "file is not UTF-8")
            continue
        texts[rel] = text
        if not mine:
            continue
        if issues := scan_text(rel, text):
            warn(rel, issues[0].message)
            continue
        sources[rel] = text
    # Where git can't make links, it writes one as a file with the target's name as its text. An agent sees only that
    # name: it is no rule, and doesn't bring the target.
    for rel, text in list(sources.items()):
        named = posixpath.normpath(posixpath.join(posixpath.dirname(rel), text.strip()))
        if "\n" not in text.strip() and named != rel and named in inputs.sources:
            del sources[rel]
    for rel, target in inputs.links.items():
        # as if it included its target
        texts[rel] = "@" + posixpath.relpath(target, posixpath.dirname(rel) or ".").replace(" ", "\\ ")
    if not sources:
        return result
    if inputs.tracked is None:
        inputs.tracked = project.tracked_files()
    from .chunk import AGENTS, TOOLS
    from .importer import known_rules, plan_import, read_by_itself

    def plan(agent: str | None):
        """What an agent doesn't have yet: the files it doesn't read, less what is also in those it does."""
        read = [rel for rel in texts if agent and read_by_itself(agent, rel, texts)]
        own = {rel: text for rel, text in sources.items() if rel not in read}
        if not own:
            return None
        return plan_import(
            project, list(own), source_texts=own, tracked=inputs.tracked, existing=result.chunks, core_now=result.core,
            known=known_rules(project, agent, read, texts) if agent else None,
        )

    def core_of(plan) -> str:
        if plan and plan.core and CORE not in result.rejected and not scan_text(CORE, plan.core):
            return plan.core
        return own_core

    own_core, every = result.core, plan(None)
    per_agent = {agent: plan(agent) for agent in AGENTS}
    result.core = core_of(every)
    result.core_tokens = estimate_tokens(result.core)
    result.agent_cores = {agent: core_of(p) for agent, p in per_agent.items()}
    wanted = {agent: {d.key: d.chunk.paths or d.repeated_in for d in p.drafts} if p else {} for agent, p in per_agent.items()}
    for draft in every.drafts:
        if draft.chunk.source in inputs.rules:
            continue
        if issue := next((i for i in validate([draft.chunk], []) if i.level == "error"), None):
            warn(next(iter(draft.source_hashes)), issue.message)
            continue
        # Read hints should point to the original instructions, which the agent can open.
        draft.chunk.source = next(iter(draft.source_hashes))
        # Here paths only add to what brings a rule, so one without any can have those of the folders that repeat it.
        draft.chunk.paths = draft.chunk.paths or draft.repeated_in
        draft.chunk.agents = [TOOLS, *(agent for agent in AGENTS if draft.key in wanted[agent])]
        draft.chunk.agent_paths = {
            agent: wanted[agent][draft.key] for agent in draft.chunk.agents[1:] if wanted[agent][draft.key] != draft.chunk.paths
        }
        result.chunks.append(draft.chunk)
    return result


def built_from(db: sqlite3.Connection) -> str | None:
    """The fingerprint of the files the index was built from. None if another version built it since: that one writes a
    key of its own and leaves ours, over its rules. An MCP server keeps running the version it was started with."""
    rows = db.execute("SELECT key, value FROM meta WHERE key GLOB 'rule_files_v*'").fetchall()
    return rows[0][1] if len(rows) == 1 and rows[0][0] == RULE_DIGEST else None


def _write_rules(index: Index, digest: str, result: BuildResult) -> None:
    index.db.execute("DELETE FROM meta WHERE key GLOB 'rule_files_v*'")
    index.replace_chunks(result.chunks, {
        RULE_DIGEST: digest,
        RULE_CORE: result.core,
        RULE_AGENT_CORES: json.dumps(result.agent_cores),
        RULE_NOTICES: json.dumps({
            "rejected": [rejected_line(src, why) for src, why in result.rejected.items()],
            "imports": {src: sorted(hashes) for src, hashes in result.imports.items()},
            "auto_import": result.import_warnings,
            "rules": [PurePosixPath(src).stem for src in result.rejected if src != CORE],
        }),
    })


def refresh_rules(project: Project, index: Index) -> None:
    """Rebuild from the live files only when their names or bytes change."""
    digest = _inputs(project, index).digest()  # it takes a while: an older version may build the index in the meantime
    if built_from(index.db) == digest:
        return
    with index.db:
        index.db.execute("BEGIN IMMEDIATE")
        # Another hook may have indexed this edit while we waited for the writer.
        inputs = _inputs(project, index, remember=False)  # writing now would end this transaction
        digest = inputs.digest()
        if built_from(index.db) != digest:
            _write_rules(index, digest, _inspect_inputs(project, inputs))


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
        return data.get("rejected", []) + data.get("auto_import", []) + import_notices(project, data.get("imports", {}))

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
    inputs = _inputs(project)
    tracked = inputs.tracked or project.tracked_files()
    result = _inspect_inputs(project, inputs, tracked)
    if not result.errors:
        with Index(project.db_path) as index, index.db:
            index.db.execute("BEGIN IMMEDIATE")
            current = _inputs(project)
            if current != inputs:
                inputs = current
                result = _inspect_inputs(project, inputs, inputs.tracked or tracked)
            if not result.errors:
                _write_rules(index, inputs.digest(), result)
    result.warnings += result.import_warnings + import_notices(project, result.imports)
    return result
