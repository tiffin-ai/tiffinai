"""`tiffinai import`: split an existing CLAUDE.md, AGENTS.md or rules folder into chunks.

The split is rule-based, so it needs no model and no network: one chunk per
section, one per bullet in a file without sections, with type, priority and
paths guessed from the text. Short setup text goes into core.md. The result is
written as plain files for a person to review before `tiffinai build`.
"""

from __future__ import annotations

import posixpath
import re
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path, PurePosixPath

from . import provenance, scope
from .chunk import Chunk, ChunkError, _as_list, load_chunks, split_frontmatter
from .export import END, PREFIX, START
from .project import CONTEXT_DIR, Project
from .scaffold import CORE_TEMPLATE
from .text import STOPWORDS, estimate_tokens, glob_match

IMPORT_DIR = "imported"
MAX_CHUNK_TOKENS = 300  # bigger sections are split at sub-headings, then between blocks
CORE_BUDGET = 250  # core.md must stay small; whatever doesn't fit becomes chunks
MIN_FOLDER_FILES = 10  # a heading's word names a folder only if the folder holds at least this many code files
MAX_INFERRED_PATHS = 8  # a text naming more files than this is an overview, not a scoped rule
INSTRUCTION_FILES = ("CLAUDE.md", "AGENTS.md", ".cursorrules")
RULE_DIRS = (".cursor", ".claude")  # <dir>/rules/ holds one rule per file

HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
ITEM = re.compile(r"^(\s*)([-*+]|\d+[.)])\s+")
RULE_LINE = re.compile(r"^\s*([-*_])(\s*\1){2,}\s*$")  # --- or *** separators
INCLUDE_LINE = re.compile(r"^\s*@[\w./~-]+\s*$")  # Claude Code's `@file` include lines
CODE_SPAN = re.compile(r"`([^`\s]+)`")
BARE_PATH = re.compile(r"(?<![\w./`:-])((?:[\w.-]+/)+[\w.*-]*)")
WHY_LINE = re.compile(
    r"(?im)^[ \t]*(?:[-*+][ \t]+)?(?:\*\*|__)?(?:why|reason|rationale)(?:\*\*|__)?[ \t]*:[ \t]*(?:\*\*|__)?[ \t]*(.+?)[ \t]*$"
)
LABEL_BOLD = re.compile(r"^\*\*([^*\n]{1,40}?)(?::\*\*|\*\*:)\s+")
LABEL_PLAIN = re.compile(r"^([^:\n]{1,40}?):\s+")

CORE_HINT = re.compile(
    r"(?i)\b(set ?up|install(ation|ing)?|getting started|quick ?start|commands?|build(ing)?|tests?|testing"
    r"|stack|prerequisites|dev(elopment)? environment|running)\b"
)
CORE_START = re.compile(r"(?i)^(to )?(set ?up|install|run|build|test)\b")
PROCEDURE_HINT = re.compile(
    r"(?i)\b(how to|set ?up|install(ation|ing)?|getting started|quick ?start|deploy(ment|ing)?|releas(e|es|ing)"
    r"|workflow|process|steps?|commands?|build(ing)?|running|migrat(e|ion|ions|ing))\b"
)
CONCEPT_HINT = re.compile(
    r"(?i)\b(overview|architecture|structure|layout|design|about|background|glossary|terminology|concepts?"
    r"|module map|domain|data model|how it works)\b"
)
REFERENCE_HINT = re.compile(r"(?i)\b(references?|links|resources|documentation|docs|see also|contacts?)\b")
MUST_HINT = re.compile(r"(?i)\b(must|never|always|do not|don't|required|mandatory|forbidden|important|critical)\b")
ORDERED_LINE = re.compile(r"(?m)^\s*\d+[.)]\s")
ID_SKIP = STOPWORDS | {"must", "never", "always", "should", "don", "dont", "do"}


# --- reading the sources -------------------------------------------------------


@dataclass
class Source:
    rel: str
    text: str
    folder: str = ""  # folder the file's rules apply to ("" = the whole repo)
    is_rule_file: bool = False  # .cursor/rules/*.mdc, .claude/rules/*.md: one rule per file
    paths: list[str] = field(default_factory=list)
    always: bool = False  # Cursor's alwaysApply: keep sending it on every task
    description: str = ""
    checksum: str = ""


def _rules_dir_at(parts: tuple[str, ...]) -> int:
    """Index of `.cursor` / `.claude` in a path inside `<that>/rules/`, or -1."""
    for i in range(len(parts) - 2):
        if parts[i] in RULE_DIRS and parts[i + 1] == "rules":
            return i
    return -1


def _is_own_output(rel: str) -> bool:
    """Our own chunks, or files `tiffinai export` wrote: importing those would loop."""
    p = PurePosixPath(rel)
    return not p.parts or p.parts[0] == CONTEXT_DIR or p.name.startswith(PREFIX)


def is_importable(rel: str) -> bool:
    p = PurePosixPath(rel)
    if _is_own_output(rel):
        return False
    if p.name in INSTRUCTION_FILES:
        return True
    return _rules_dir_at(p.parts) >= 0 and p.suffix in (".md", ".mdc")


CLAUDE_FILES = ("CLAUDE.md", ".claude/CLAUDE.md", "CLAUDE.local.md")
INCLUDED = re.compile(r"(?<!\S)@((?:\\ |\S)+)")  # the file an `@file` names, anywhere in a line, with any space in it escaped
INCLUDE_HOPS = 4  # an included file can include others, this many deep
CODE = re.compile(r"(?<!`)(`+)(?!`).+?(?<!`)\1(?!`)")  # a code span: an `@file` in one is only text


def claude_files_for(rel: str) -> list[str]:
    """Where a file of Claude Code's own keeps it from reading this AGENTS.md: beside it, or at the top of the
    project, where a session usually starts."""
    return list(dict.fromkeys(posixpath.join(at, name) for at in (_load_folder(PurePosixPath(rel)), "") for name in CLAUDE_FILES))


def _includes(rel: str, text: str) -> set[str]:
    """The files an instruction file names with `@file`, each seen from the file's own folder. Not those in code."""
    lines, prose, i = text.split("\n"), [], 0
    while i < len(lines):
        if FENCE.match(lines[i]):
            i = _fence_end(lines, i)
        else:
            prose.append(CODE.sub("`", lines[i]))
        i += 1
    named = (name.replace("\\ ", " ") for name in INCLUDED.findall("\n".join(prose)))
    return {posixpath.normpath(posixpath.join(posixpath.dirname(rel), name)) for name in named}


def _with_includes(files: set[str], texts: dict[str, str]) -> set[str]:
    """These files, and those that Claude Code reads with them because they are included. Includes in files that are
    not instruction files aren't followed."""
    seen = level = files & texts.keys()
    for _ in range(INCLUDE_HOPS):
        level = {name for file in level for name in _includes(file, texts[file])} & (texts.keys() - seen)
        seen = seen | level
    return seen


def _included(rel: str, texts: dict[str, str]) -> bool:
    """Whether Claude Code gets this AGENTS.md through an include in a CLAUDE.md that it reads: one at the top of the
    project, or in a folder on the way to the file."""
    folder = PurePosixPath(_load_folder(PurePosixPath(rel)))
    return rel in _with_includes({posixpath.join(at.as_posix(), name).removeprefix("./") for at in (folder, *folder.parents) for name in CLAUDE_FILES}, texts)


def read_by_itself(agent: str, rel: str, texts: dict[str, str]) -> bool:
    """Whether an agent loads this instruction file without Tiffin AI. ``texts``: the project's instruction files.

    Claude Code reads CLAUDE.md and .claude/rules/. It reads an AGENTS.md only if no CLAUDE.md is beside it or at the
    top of the project, or if one of those includes it (https://code.claude.com/docs/en/memory#agents-md). Codex reads
    the AGENTS.md at the top of the project. Neither reads Cursor's rules."""
    p = PurePosixPath(rel)
    at = _rules_dir_at(p.parts)
    if agent == "claude":
        if p.name in ("CLAUDE.md", "CLAUDE.local.md") or (at >= 0 and p.parts[at] == ".claude"):
            return True
        if p.name == "AGENTS.md":
            return not any(f in texts for f in claude_files_for(rel)) or _included(rel, texts)
        return False
    return agent == "codex" and rel == "AGENTS.md"


def known_rules(project: Project, agent: str, read: Collection[str], texts: dict[str, str]) -> dict[str, set[str]]:
    """The rules an agent has from the files it reads by itself, and in which folders it has each of them. A file at the
    top of the project ("") is read when a session starts, one in a folder only for work in there, a rule file with
    paths only for those, and what a file includes comes with it."""
    units: dict[str, list[str]] = {}
    known: dict[str, set[str]] = defaultdict(set)
    for rel in read:
        src = load_source(project, rel, texts[rel])
        where = _folders(src.paths) if src.is_rule_file and src.paths else {src.folder}
        for file in _with_includes({rel}, texts) if agent == "claude" else {rel}:
            if file not in units:
                units[file] = [_rule_key(*extract_why(unit.body)) for unit in source_units(load_source(project, file, texts[file]))]
            for key in units[file]:
                known[key] |= where
    return known


def _folders(paths: Iterable[str]) -> set[str]:
    """``paths`` with those for a whole folder (`src/**`, `src/**/*`) as the folder, as ``_inside`` takes them."""
    return {re.sub(r"(?:^|/)\*\*(?:/\*)?$", "", path.removeprefix("./")) for path in paths}


def _inside(path: str, folders: Collection[str]) -> bool:
    return any(not folder or path == folder or path.startswith(folder + "/") for folder in folders)


def find_sources(project: Project, tracked: list[str] | None = None) -> list[str]:
    """CLAUDE.md, AGENTS.md, .cursorrules and rule folders in the repo; root files first."""
    found = [rel for rel in (project.tracked_files() if tracked is None else tracked) if is_importable(rel)]

    def order(rel: str) -> tuple[int, int, str]:
        p = PurePosixPath(rel)
        rank = INSTRUCTION_FILES.index(p.name) if p.name in INSTRUCTION_FILES else len(INSTRUCTION_FILES)
        return (len(_load_folder(p).split("/")) if _load_folder(p) else 0, rank, rel)

    return sorted(found, key=order)


def expand_sources(project: Project, given: list[Path]) -> list[str]:
    """Turn files and folders named on the command line into project-relative files."""
    out: list[str] = []
    for item in given:
        path = Path(item).resolve()
        if path.is_dir():
            files = [project.rel(f) for f in path.rglob("*") if f.is_file() and f.suffix in (".md", ".mdc")]
        elif path.is_file():
            files = [project.rel(path)]
        else:
            raise FileNotFoundError(f"{item} not found")
        out += sorted(f for f in files if not _is_own_output(f) and f not in out)
    return out


def _load_folder(p: PurePosixPath) -> str:
    """The folder a nested instruction file is about (packages/api/CLAUDE.md -> packages/api)."""
    at = _rules_dir_at(p.parts)
    parts = p.parts[:at] if at >= 0 else p.parts[:-1]
    if at < 0 and parts and parts[-1] == ".claude":
        parts = parts[:-1]
    return "/".join(parts)


def _clean_source(text: str) -> str:
    text = text.replace("\r\n", "\n").lstrip("﻿")
    while START in text:  # drop the section `tiffinai export` writes into AGENTS.md
        before, rest = text.split(START, 1)
        if END not in rest:
            break
        text = before + rest.split(END, 1)[1]
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    return "\n".join(line for line in text.split("\n") if not INCLUDE_LINE.match(line))


def load_source(project: Project, rel: str, text: str | None = None) -> Source:
    p = PurePosixPath(rel)
    if text is None:
        text = (project.root / rel).read_text(encoding="utf-8", errors="replace")
    src = Source(rel=rel, text="", folder=_load_folder(p), is_rule_file=_rules_dir_at(p.parts) >= 0, checksum=provenance.digest(text))
    if src.is_rule_file:
        import yaml

        try:
            meta, text = split_frontmatter(text)
        except (ChunkError, yaml.YAMLError):
            meta = {}
        src.paths = _as_list(meta.get("globs")) + _as_list(meta.get("paths"))
        src.always = meta.get("alwaysApply") is True
        at = _rules_dir_at(p.parts)
        if src.folder and p.parts[at] == ".claude":  # Claude Code sees them from the folder that holds .claude
            src.paths = [f"{src.folder}/{path.removeprefix('./')}" for path in src.paths]
        # Claude Code loads a rule of its own without paths at the start of every session.
        src.always = src.always or (at == 0 and p.parts[0] == ".claude" and not src.paths)
        src.description = str(meta.get("description") or "").strip()
    if src.folder and not src.paths:
        src.paths = [f"{src.folder}/**"]
    src.text = _clean_source(text)
    return src


# --- markdown structure ----------------------------------------------------------


@dataclass
class Section:
    level: int
    title: str
    lines: list[str] = field(default_factory=list)  # its own text, before any sub-heading
    children: list["Section"] = field(default_factory=list)


@dataclass
class Block:
    kind: str  # "item" (bullet), "steps" (a numbered list), "code" or "para"
    text: str


def _clean_inline(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"`|\*\*|__", "", text)).strip()


def _fence_end(lines: list[str], i: int) -> int:
    opening = FENCE.match(lines[i]).group(1)  # type: ignore[union-attr]
    for j in range(i + 1, len(lines)):
        m = FENCE.match(lines[j])
        if m and m.group(1)[0] == opening[0] and len(m.group(1)) >= len(opening):
            return j
    return len(lines) - 1


def parse_sections(text: str) -> tuple[Section, str]:
    """Split markdown into nested sections. Returns the root (its lines are the preamble) and the title."""
    root = Section(0, "")
    stack = [root]
    lines = text.split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]
        if FENCE.match(line):
            end = _fence_end(lines, i)
            stack[-1].lines.extend(lines[i : end + 1])
            i = end + 1
            continue
        heading = HEADING.match(line)
        if heading:
            section = Section(len(heading.group(1)), _clean_inline(heading.group(2)))
            while stack[-1].level >= section.level:
                stack.pop()
            stack[-1].children.append(section)
            stack.append(section)
        elif not RULE_LINE.match(line):
            stack[-1].lines.append(line)
        i += 1
    # One top-level `# Title` heading over everything is the document's title, not a section.
    if not "".join(root.lines).strip() and len(root.children) == 1 and root.children[0].level == 1:
        title = root.children[0]
        return title, title.title
    return root, ""


def section_text(section: Section) -> str:
    parts = ["\n".join(section.lines).strip()]
    for child in section.children:
        parts.append(f"{'#' * child.level} {child.title}\n\n{section_text(child)}".strip())
    return "\n\n".join(p for p in parts if p).strip()


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" \t"))


def _item_end(lines: list[str], i: int) -> int:
    """Index just past the list item starting at ``i`` (its wrapped lines and sub-items included)."""
    base, j = _indent(lines[i]), i + 1
    while j < len(lines):
        line = lines[j]
        if not line.strip():
            k = j
            while k < len(lines) and not lines[k].strip():
                k += 1
            if k < len(lines) and _indent(lines[k]) > base:
                j = k
                continue
            break
        if _indent(line) > base:
            j = _fence_end(lines, j) + 1 if FENCE.match(line) else j + 1
            continue
        if ITEM.match(line) or FENCE.match(line) or HEADING.match(line):
            break
        j += 1  # a wrapped line of the same item
    return j


def split_blocks(lines: list[str]) -> list[Block]:
    blocks: list[Block] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        if FENCE.match(line):
            end = _fence_end(lines, i)
            blocks.append(Block("code", "\n".join(lines[i : end + 1])))
            i = end + 1
            continue
        item = ITEM.match(line)
        if item:
            end = _item_end(lines, i)
            text = "\n".join(lines[i:end]).rstrip()
            if item.group(2)[0].isdigit():
                if blocks and blocks[-1].kind == "steps":
                    blocks[-1].text += "\n" + text
                else:
                    blocks.append(Block("steps", text))
            else:
                blocks.append(Block("item", text))
            i = end
            continue
        end = i
        while end < len(lines) and lines[end].strip() and not FENCE.match(lines[end]) and not ITEM.match(lines[end]):
            end += 1
        blocks.append(Block("para", "\n".join(lines[i:end])))
        i = end
    return blocks


def join_blocks(blocks: list[Block]) -> str:
    out = ""
    for k, b in enumerate(blocks):
        tight = k > 0 and b.kind == "item" and blocks[k - 1].kind == "item"
        out += ("\n" if tight else "\n\n") + b.text if out else b.text
    return out.strip()


def item_text(text: str) -> str:
    """A bullet's text without its marker, with sub-items kept relative."""
    lines = text.split("\n")
    width = len(ITEM.match(lines[0]).group(0))  # type: ignore[union-attr]
    rest = [line[width:] if not line[:width].strip() else line.lstrip() for line in lines[1:]]
    return "\n".join([lines[0][width:], *rest]).strip()


# --- units: the pieces that become chunks -----------------------------------------


@dataclass
class Unit:
    description: str
    body: str
    kind: str  # "intro", "bullet", "steps", "section", "file"
    origin: str  # where it came from, shown in the review note
    core: bool = False  # setup or test text that belongs in core.md
    id_hint: str = ""
    titles: tuple[str, ...] = ()  # the headings it is under, outermost first


def label_of(text: str) -> str:
    """The `Label:` a bullet starts with ("Setup: run uv sync" -> "Setup"), if it is short."""
    m = LABEL_BOLD.match(text) or LABEL_PLAIN.match(text)
    if not m:
        return ""
    label = _clean_inline(m.group(1))
    return label if label and len(label.split()) <= 5 else ""


def first_clause(text: str, limit: int = 80) -> str:
    first = _clean_inline(text.strip().split("\n", 1)[0])
    clause = re.split(r"(?<=[.;:!?])\s+", first, maxsplit=1)[0].rstrip(".;:!? ")
    if len(clause) > limit:
        clause = clause[:limit].rsplit(" ", 1)[0] + "..."
    return clause


def _pack(blocks: list[Block], description: str, origin: str, titles: tuple[str, ...] = ()) -> list[Unit]:
    """Group blocks into pieces under the size cap, never splitting a block."""
    groups: list[list[Block]] = []
    current: list[Block] = []
    used = 0
    for b in blocks:
        cost = estimate_tokens(b.text) + 1
        if current and used + cost > MAX_CHUNK_TOKENS:
            groups.append(current)
            current, used = [], 0
        current.append(b)
        used += cost
    if current:
        groups.append(current)
    if len(groups) == 1:
        return [Unit(description, join_blocks(groups[0]), "section", origin, titles=titles)]
    return [
        Unit(f"{description} (part {n})", join_blocks(g), "section", f"{origin}, part {n}", titles=titles)
        for n, g in enumerate(groups, 1)
    ]


def section_units(section: Section, parent: str = "", above: tuple[str, ...] = ()) -> list[Unit]:
    titles = (*above, section.title)
    description = f"{parent}: {section.title}" if parent else section.title
    origin = f'section "{section.title}"'
    body = section_text(section)
    if not body:
        return []
    if estimate_tokens(body) <= MAX_CHUNK_TOKENS:
        return [Unit(description, body, "section", origin, core=bool(CORE_HINT.search(section.title)), titles=titles)]
    units: list[Unit] = []
    if "".join(section.lines).strip():
        units += _pack(split_blocks(section.lines), description, origin, titles)
    for child in section.children:
        units += section_units(child, section.title, titles)
    return units


def preamble_units(lines: list[str]) -> list[Unit]:
    """Text before the first section: opening paragraphs, then one unit per bullet."""
    units: list[Unit] = []
    for b in split_blocks(lines):
        if b.kind == "item":
            text = item_text(b.text)
            label = label_of(text)
            core = bool(CORE_HINT.search(label)) if label else bool(CORE_START.match(_clean_inline(text)))
            description = label or first_clause(text)
            units.append(Unit(description, text, "bullet", f'bullet "{description}"', core=core))
        elif b.kind == "steps":
            description = first_clause(item_text(b.text.split("\n", 1)[0]))
            units.append(Unit(description, b.text, "steps", f'steps "{description}"'))
        elif units and (b.kind == "code" or (b.kind == "para" and units[-1].kind == "intro")):
            units[-1].body += "\n\n" + b.text
        else:
            units.append(Unit("Project overview", b.text, "intro", "opening text", core=True))
    return units


def source_units(src: Source) -> list[Unit]:
    root, title = parse_sections(src.text)
    if src.is_rule_file:
        stem = PurePosixPath(src.rel).stem
        description = src.description or title or stem.replace("-", " ").replace("_", " ").capitalize()
        body = section_text(root)
        if estimate_tokens(body) <= MAX_CHUNK_TOKENS:
            return [Unit(description, body, "file", src.rel, id_hint=stem)] if body else []
        own = "\n".join(root.lines).strip()
        units = [Unit(description, own, "file", "opening text", id_hint=stem)] if own else []
        for child in root.children:
            units += section_units(child, description)
        return units
    units = preamble_units(root.lines)
    for child in root.children:
        units += section_units(child)
    return units


# --- guessing the metadata ---------------------------------------------------------


def guess_type(description: str, body: str) -> str:
    if PROCEDURE_HINT.search(description):
        return "procedure"
    if CONCEPT_HINT.search(description):
        return "concept"
    if REFERENCE_HINT.search(description):
        return "reference"
    if len(ORDERED_LINE.findall(body)) >= 2:
        return "procedure"
    return "rule"


def guess_priority(body: str, chunk_type: str) -> str:
    if MUST_HINT.search(body):
        return "must"
    return "info" if chunk_type in ("concept", "reference") else "should"


def extract_why(body: str) -> tuple[str, str]:
    """Move a `Why:` line out of the body into the chunk's why field."""
    m = WHY_LINE.search(body)
    if not m:
        return body, ""
    why = m.group(1).strip().strip("*_").strip()
    body = (body[: m.start()] + body[m.end() :]).strip()
    return re.sub(r"\n{3,}", "\n\n", body), why


def make_id(text: str) -> str:
    """A short id from the description's key words ("Hooks (hooks.py) must never break" -> "hooks-break")."""
    words: list[str] = []
    without_files = re.sub(r"\(\s*[\w*-]*[./][\w./*-]*\s*\)", " ", text.lower())  # drop "(hooks.py)"
    for w in re.findall(r"[a-z0-9]+", without_files):
        if (len(w) > 1 or w.isdigit()) and w not in ID_SKIP and w not in words:
            words.append(w)
    return "-".join(words[:5]) or "-".join(re.findall(r"[a-z0-9]+", text.lower())[:5]) or "imported"


def _path_slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "source"


# Which files a rule is about, going by the headings it is under.
ABOUT_TESTS = re.compile(r"(?i)\b(tests?|testing|specs?|fixtures?)\b")
ABOUT_CODE = re.compile(
    r"(?i)\b(cod(e|ing)|styles?|conventions?|naming|imports?|errors?|exceptions?|logging|typ(es?|ing)|comments?|docstrings?"
    r"|architecture|structure|layering|boundaries|concurrency|thread|performance|database|quer(y|ies)|security|validation)\b"
)
# Work that happens around the code: no file being open says these rules are needed now.
ABOUT_PROCESS = re.compile(
    r"(?i)\b(commits?|pull requests?|prs?|branch(es|ing)?|reviews?|releas\w*|deploy\w*|ci|changelog|issues?|audits?|complet\w+|skills?|commands?)\b"
)
CODE_EXTENSIONS = {"py", "ts", "tsx", "js", "jsx", "mjs", "vue", "svelte", "php", "rb", "go", "rs", "java", "kt", "cs", "swift", "scala", "c", "cc", "cpp", "h"}
TEST_GLOBS = (
    "**/tests/**", "**/test/**", "**/__tests__/**", "**/spec/**", "**/*.{test,spec}.{ts,tsx,js,jsx,mjs}", "**/test_*.py", "**/*_test.{py,go}",
    "**/*Test.{php,java,kt,cs}",
)
STYLE_EXTENSIONS = ("css", "scss", "sass", "less")
# Heading words that mean a part of the code the folder may call something else.
FOLDER_NAMES = {"frontend": ("frontend", "client", "web", "ui"), "backend": ("backend", "server", "api")}


class PathIndex:
    """Turns what a rule says about files, in its text and its headings, into globs over the repo's real files."""

    def __init__(self, tracked: list[str]):
        self.files = set(tracked)
        self.dirs: set[str] = set()
        self.by_name: dict[str, list[str]] = defaultdict(list)
        for f in tracked:
            parts = f.split("/")
            self.dirs.update("/".join(parts[:k]) for k in range(1, len(parts)))
            self.by_name[parts[-1]].append(f)

    def resolve(self, token: str, folder: str = "") -> list[str]:
        token = token.strip().lstrip("([\"'").rstrip(".,;:)]\"'")
        while token.startswith("./"):
            token = token[2:]
        token = token.lstrip("/")
        if not token or "://" in token or "@" in token or token.startswith("www."):
            return []
        for cand in ([f"{folder}/{token}"] if folder else []) + [token]:
            if any(ch in cand for ch in "*?{"):
                if any(glob_match(f, cand) for f in self.files):
                    return [cand]
                continue
            bare = cand.rstrip("/")
            if not cand.endswith("/") and bare in self.files:
                return [bare]
            if bare in self.dirs:
                return [f"{bare}/**"]
        if "/" not in token and "." in token.strip("."):  # a bare file name like `hooks.py`
            hits = [f for f in self.by_name.get(token, []) if not folder or f.startswith(f"{folder}/")]
            if 1 <= len(hits) <= 3:
                return hits
        return []

    @cached_property
    def test_globs(self) -> list[str]:
        """Where this repo keeps its tests."""
        left = {f for f in self.files if f.rsplit(".", 1)[-1] in CODE_EXTENSIONS}
        found = []
        for glob in TEST_GLOBS:
            hits = {f for f in left if glob_match(f, glob)}
            if hits:
                found.append(glob)
                left -= hits
        return found

    @cached_property
    def code_globs(self) -> list[str]:
        """The languages this repo is written in: those with at least a tenth of its code files."""
        counts = Counter(f.rsplit(".", 1)[-1] for f in self.files if f.rsplit(".", 1)[-1] in CODE_EXTENSIONS)
        main = sorted(ext for ext, n in counts.items() if n * 10 >= sum(counts.values()))
        return [f"**/*.{main[0]}" if len(main) == 1 else f"**/*.{{{','.join(main)}}}"] if main else []

    @cached_property
    def folder_sizes(self) -> Counter[str]:
        """How many code files, tests aside, are in folders of each name, anywhere in the repo."""
        code = [f for f in self.files if f.rsplit(".", 1)[-1] in CODE_EXTENSIONS and not any(glob_match(f, g) for g in self.test_globs)]
        sizes = Counter(name for f in code for name in {p.lower() for p in f.split("/")[:-1]})
        # A folder with most of the code, often named after the project, doesn't narrow anything down.
        return Counter({name: n for name, n in sizes.items() if n <= len(code) * 0.6})

    def about(self, titles: tuple[str, ...]) -> list[str]:
        """Files a rule under these headings applies to, or none if the headings don't say. Tests win;
        otherwise the innermost heading that names code in general, or a folder, decides. Where a
        heading could mean either, code wins: a rule sent too often beats one never sent."""
        if any(ABOUT_TESTS.search(t) for t in titles):
            return list(self.test_globs)
        for title in reversed(titles):
            if named := self._files_in_title(title):
                return named
            if ABOUT_PROCESS.search(title):
                continue
            globs = list(self.code_globs) if ABOUT_CODE.search(title) else self._named_in(title)
            if globs:
                return globs
        return []

    def _files_in_title(self, title: str) -> list[str]:
        for word in title.split():
            name = word.strip("()[],:;")
            if ("/" in name or "." in name) and (files := self.resolve(name)) and scope.heading_governs(title, name):
                return files
        return []

    def _named_in(self, title: str) -> list[str]:
        globs = []
        for word in re.findall(r"[a-z][\w-]{2,}", title.lower()):
            if word == "css":
                globs += [f"**/*.{e}" for e in STYLE_EXTENSIONS if any(f.endswith("." + e) for f in self.files)]
            elif word not in STOPWORDS:
                names = FOLDER_NAMES.get(word, (word, word.removesuffix("s")))
                name = next((n for n in names if self.folder_sizes[n] >= MIN_FOLDER_FILES), None)
                if name:
                    globs.append(f"**/{self._as_written(name)}/**")
        return list(dict.fromkeys(globs))

    def _as_written(self, name: str) -> str:
        return Counter(p for f in self.files for p in f.split("/")[:-1] if p.lower() == name).most_common(1)[0][0]

    def named(self, text: str, folder: str = "") -> tuple[list[str], list[str]]:
        """The files a text is about, and those it only mentions (see ``scope``)."""
        files: list[list[str]] = []

        def number(m: re.Match[str]) -> str:
            token = m[1]
            found = [
                path for path in self.resolve(token, folder)
                if path.rsplit("/", 1)[-1] not in INSTRUCTION_FILES and not path.startswith(f"{CONTEXT_DIR}/")
            ]
            if not found:
                return m[0]
            files.append(found)
            rest = "" if m[0].startswith("`") else token[len(token.rstrip(".,;:")) :]  # the end of the sentence, not of the name
            return f"{scope.START}{len(files) - 1}{scope.END}{rest}"

        about = scope.governed(BARE_PATH.sub(number, CODE_SPAN.sub(number, text)))
        governs = list(dict.fromkeys(path for n, found in enumerate(files) if n in about for path in found))
        if len(governs) > MAX_INFERRED_PATHS:
            governs = []
        return governs, list(dict.fromkeys(path for found in files for path in found if path not in governs))


# --- the plan --------------------------------------------------------------------


@dataclass
class Draft:
    chunk: Chunk  # chunk.source is the file it will be written to
    origin: str  # e.g. 'CLAUDE.md, bullet "Module map"'
    status: str = "new"  # new | overwrite | exists (left alone)
    mentions: list[str] = field(default_factory=list)  # files it names and may be about: no paths were set
    source_hashes: dict[str, str] = field(default_factory=dict)
    key: str = ""  # the same for the same rule in another file
    repeated_in: list[str] = field(default_factory=list)  # for a rule without paths: those of the folders that repeat it


@dataclass
class ImportPlan:
    sources: list[str]
    drafts: list[Draft] = field(default_factory=list)
    core: str = ""  # the new core.md ("" = leave core.md alone)
    core_from: list[str] = field(default_factory=list)
    core_sources: dict[str, str] = field(default_factory=dict)
    duplicates: list[str] = field(default_factory=list)
    pointers: list[str] = field(default_factory=list)  # skipped: they only point at instruction files


POINTER_TO_FILE = re.compile(
    r"(?i)\b(read|see|follow|check|refer to|lives? in|is in|are in)\b[^.\n]{0,60}"
    r"(AGENTS|CLAUDE|GEMINI)\.md|\.cursorrules|copilot-instructions\.md"
)
ABOUT_ITSELF = re.compile(
    r"(?i)\bread (it|this|them|that)( file| guide| document)? (first|before)\b"
    r"|\b(this|the) (file|document|guide) (is|contains|explains|describes|covers)\b"
    r"|\bguide for (ai )?(coding )?agents\b"
)
POINTER_MAX_TOKENS = 60


def is_pointer(text: str) -> bool:
    """A short passage that only sends the reader to an instruction file ("All guidance lives in
    AGENTS.md. Read it first.") or describes the file itself. Once its content is imported, such a
    line would just tell the agent to load the whole file again, so it isn't imported."""
    return estimate_tokens(text) <= POINTER_MAX_TOKENS and bool(POINTER_TO_FILE.search(text) or ABOUT_ITSELF.search(text))


def path_text(body: str) -> str:
    """The text to take paths from. In a list of separate rules, a file one bullet names says
    nothing about the others, so only the section's own prose counts."""
    blocks = split_blocks(body.split("\n"))
    if sum(b.kind == "item" for b in blocks) < 2:
        return body
    return "\n\n".join(b.text for b in blocks if b.kind != "item")


def _applies_to(paths: PathIndex, unit: Unit, body: str, folder: str) -> tuple[list[str], list[str]]:
    """Globs for the files a rule is about, from its headings and what it says about the files it names.
    If that gives none, also the files it names without it being clear that it is about them."""
    from_titles = paths.about(unit.titles)
    if from_titles and from_titles in (paths.test_globs, paths.code_globs):
        return from_titles, []
    found = list(dict.fromkeys(paths.named(path_text(body), folder)[0] + from_titles))
    return found, [] if found else [path for files in paths.named(body, folder) for path in files]


def _norm(text: str) -> str:
    return re.sub(r"[\W_]+", " ", text.lower()).strip()


LAYOUT = re.compile(r"^\s*(?:[-*+]|#{1,6})\s+")
BOLD = re.compile(r"(?<![\w/`])\*\*(?=\S)([^*]+?)(?<=\S)\*\*(?!\w)")


def _same(text: str) -> str:
    """The text without what doesn't change its meaning: bullets, heading levels, bold, backticks, line breaks and a
    final full stop. Case, numbers and symbols stay: `getUser` is not `GetUser`, and "> 5" is not "< 5"."""
    lines, i = text.split("\n"), 0
    while i < len(lines):
        if FENCE.match(lines[i]):  # in code, a # or a - is part of it
            i = _fence_end(lines, i)
        else:
            lines[i] = BOLD.sub(r"\1", LAYOUT.sub("", lines[i]))
        i += 1
    return re.sub(r"\s+", " ", "\n".join(lines).replace("`", "")).strip().removesuffix(".")


def _rule_key(body: str, why: str) -> str:
    """What two files must share to have the same rule. The reason counts: each folder gets its own."""
    return f"{_same(body)}\n{_same(why)}"


def import_folder(rel: str) -> str:
    """Where chunks from one source go: .context/imported/<source>/."""
    p = PurePosixPath(rel)
    at = _rules_dir_at(p.parts)
    name = "/".join(p.parts[: at + 2]) if at >= 0 else rel
    return f"{CONTEXT_DIR}/{IMPORT_DIR}/{_path_slug(name)}"


def _render_core(units: list[Unit]) -> str:
    parts = ["\n".join(CORE_TEMPLATE.splitlines()[:2])]
    previous = ""
    for u in units:
        if u.kind == "bullet":
            text = "- " + u.body.replace("\n", "\n  ")
        elif u.kind == "section":
            text = f"## {u.description}\n\n{u.body}"
        else:
            text = u.body
        if u.kind == "bullet" and previous == "bullet":
            parts[-1] += "\n" + text
        else:
            parts.append(text)
        previous = u.kind
    return "\n\n".join(parts) + "\n"


def _elsewhere(chunk: Chunk, folder: str) -> bool:
    """Whether a rule file is only for other folders than this one, by the part of its paths before any wildcard."""
    paths = [path.removeprefix("./") for path in chunk.paths]
    fixed = [path if (head := re.split(r"[*?[{]", path)[0]) == path else head.rpartition("/")[0] for path in paths]
    return bool(fixed) and chunk.scope != "global" and not any(_inside(at, {folder}) or _inside(folder, {at}) for at in fixed)


def _add_repeat(draft: Draft, paths: list[str]) -> None:
    """Another file has this rule too: it applies where either of them does."""
    if draft.chunk.scope == "global":
        return
    into = draft.chunk.paths or draft.repeated_in
    into += [path for path in paths if path not in into]


def plan_import(
    project: Project, sources: list[str] | None = None, force: bool = False, *,
    source_texts: dict[str, str] | None = None, tracked: list[str] | None = None,
    existing: list[Chunk] | None = None, core_now: str | None = None, known: Mapping[str, Collection[str]] | None = None,
) -> ImportPlan:
    """Work out every chunk an import would write, without writing anything.

    With ``source_texts`` it is for the hooks, which send each rule wherever a file has it: a rule in several folders
    gets the paths of all of them, and a rule file for other folders doesn't count as having it. ``known``: rules to
    leave out, each only in the folders it is known in (see ``known_rules``). An import writes a rule once, for the
    first file that has it, and takes rules with the same words for the same."""
    rels = find_sources(project, tracked) if sources is None else sources
    plan = ImportPlan(sources=rels)
    paths = PathIndex(project.tracked_files() if tracked is None else tracked)
    if existing is None:
        existing, _ = load_chunks(project.context_dir, project.root)
    known_ids = {c.id: c.source for c in existing}
    if core_now is None:
        core_now = project.core_text()
    core_body, prior_sources, core_hash = provenance.unpack(core_now)
    replace_core = force and bool(prior_sources) and prior_sources.keys() <= set(rels) and provenance.digest(core_body) == core_hash
    core_writable = not project.core_file.exists() or core_now.strip() == CORE_TEMPLATE.strip() or replace_core
    everywhere = source_texts is not None
    core_key = "" if core_writable else (_same if everywhere else _norm)(core_body)
    core_units: list[Unit] = []
    core_used = 0
    seen: dict[str, str] = {}
    drafts: dict[str, Draft] = {}
    repeats: dict[str, list[list[str]]] = defaultdict(list)
    used_ids: set[str] = set()

    for rel in rels:
        src = load_source(project, rel, None if source_texts is None else source_texts[rel])
        folder = import_folder(rel)
        # Chunks this source wrote last time are not duplicates; their files are checked below.
        others: dict[str, list[Chunk]] = defaultdict(list)
        for chunk in existing:
            if not chunk.source.startswith(folder + "/"):
                others[_rule_key(chunk.body, chunk.why) if everywhere else _norm(chunk.body)].append(chunk)
        for unit in source_units(src):
            origin = f"{rel}, {unit.origin}" if unit.origin != rel else rel
            words = _norm(unit.body)
            if not words:
                continue
            if not src.is_rule_file and is_pointer(unit.body):
                plan.pointers.append(origin)
                continue
            body, why = extract_why(unit.body)
            key = _rule_key(body, why) if everywhere else words
            applies, mentions = (list(src.paths), []) if src.paths or src.always else _applies_to(paths, unit, body, src.folder)
            here = set(known.get(key, ())) if known else set()
            copies = [c for c in others.get(key, ()) if not (everywhere and src.folder and _elsewhere(c, src.folder))]
            needed = [path for path in applies if not _inside(path, here)]
            if _inside(src.folder, here) or (applies and not needed):
                continue
            dup = seen.get(key) or (copies[-1].source if copies else "") or (
                "core.md" if core_key and (_same(unit.body) if everywhere else words) in core_key else "")
            if dup:
                plan.duplicates.append(f"{origin} (same as {dup})")
                if not copies:  # a rule file of yours for this folder says where the rule applies in there
                    repeats[key].append(needed)
                continue
            seen[key] = origin
            cost = estimate_tokens(unit.body) + 2
            if unit.core and core_writable and not src.is_rule_file and not src.folder and core_used + cost <= CORE_BUDGET:
                core_units.append(unit)
                plan.core_sources[rel] = src.checksum
                plan.core_from.append(origin)
                core_used += cost
                continue

            chunk_type = guess_type(unit.description, body)
            base = make_id(unit.id_hint or unit.description)
            chunk_id, n = base, 2
            while chunk_id in used_ids or known_ids.get(chunk_id, f"{folder}/{chunk_id}.md") != f"{folder}/{chunk_id}.md":
                chunk_id, n = f"{base}-{n}", n + 1
            used_ids.add(chunk_id)
            target = f"{folder}/{chunk_id}.md"
            chunk = Chunk(
                id=chunk_id,
                body=body,
                source=target,
                description=unit.description,
                type=chunk_type,
                scope="global" if src.always else "path",
                priority=guess_priority(body, chunk_type),
                paths=needed,
                why=why,
            )
            status = "new" if not (project.root / target).exists() else ("overwrite" if force else "exists")
            drafts[key] = Draft(chunk, origin, status, mentions, {rel: src.checksum}, key)
            plan.drafts.append(drafts[key])

    for key, draft in drafts.items() if everywhere else ():
        for paths_there in repeats[key]:
            _add_repeat(draft, paths_there)
    if core_units:
        plan.core = _render_core(core_units)
    elif replace_core:
        plan.core = CORE_TEMPLATE
    return plan


def _yaml(data: dict, flow_lists: bool = False) -> str:
    import yaml

    # Block style keeps one field per line; flow style only for the paths list (`paths: [a, b]`).
    flow = None if flow_lists else False
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, default_flow_style=flow, width=1000)


def names(files: list[str], limit: int = 3) -> str:
    return ", ".join(files[:limit]) + (f" and {len(files) - limit} more" if len(files) > limit else "")


def render_chunk_file(draft: Draft) -> str:
    c = draft.chunk
    notes = [f"# Imported from {draft.origin} by `tiffinai import`. Check type, priority and paths."]
    if draft.source_hashes:
        notes.append(f"# Tiffin import: {provenance.marker({'sources': draft.source_hashes})}")
    if c.paths:
        notes.append("# Sent when the agent first opens a file that matches its paths.")
    elif c.scope == "path":
        notes.append("# No paths: sent when the task's words match it. Set scope: global to send it every time.")
    if draft.mentions:
        notes.append(f"# It names {names(draft.mentions)}, but may not be about {'it' if len(draft.mentions) == 1 else 'them'}. If it is, add paths.")
    front = _yaml({"id": c.id, "description": c.description, "type": c.type, "scope": c.scope, "priority": c.priority})
    if c.paths:
        front += _yaml({"paths": c.paths}, flow_lists=True)
    if c.why:
        front += _yaml({"why": c.why})
    return "---\n" + "\n".join(notes) + "\n" + front + "---\n" + c.body.strip() + "\n"


def apply_import(project: Project, plan: ImportPlan) -> list[Path]:
    written: list[Path] = []
    for d in plan.drafts:
        if d.status == "exists":
            continue
        path = project.root / d.chunk.source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(render_chunk_file(d), encoding="utf-8")
        written.append(path)
    if plan.core:
        project.core_file.parent.mkdir(parents=True, exist_ok=True)
        core = plan.core
        if plan.core_sources:
            note = provenance.marker({"sources": plan.core_sources, "core": provenance.digest(core)})
            core += f"<!-- Tiffin import: {note} -->\n"
        project.core_file.write_text(core, encoding="utf-8")
        written.append(project.core_file)
    return written
