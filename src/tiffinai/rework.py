"""`tiffinai rework`: how often do agents break the project's rules, and who puts it right?

The edit hook checks the rules after every edit. This adds up what it found, for each day, rule and kind
of agent, in `.tiffinai/rework.db`. It keeps numbers, and nothing that was written: no code, file names,
prompts or messages.

To count a problem once for as long as it stays, the ones that are still open are remembered as hashes made
with a random key of that database. They go when the problem does, or after a week.

What the numbers mean:

- An edit counts for a rule if it left new lines in a file the rule is about. If the rule couldn't run, the
  edit is "not checked", which is never a pass. If only some of the rules about an edit ran, it is "partly
  checked": each rule keeps its own result, and the edit as a whole is not called right or wrong.
- A first attempt is a checked edit of a file in which the rule had nothing open. An edit that follows up on
  a problem is not one.
- A problem is the agent's if its own edit brought it in, as far as that can be told. What was already
  in the file is not counted.
- "Fixed" means a later edit of the file was checked and no longer had it. What went in between two commits
  can't be told apart from a fix, and what went with its file was not fixed: both count as "no fix seen".

An agent never waits for this. If the database is busy for longer than a moment, the edit is not counted, and
its day is noted in `.tiffinai/rework.skipped`.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import time
from collections import Counter
from collections.abc import Iterable
from contextlib import closing
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from .checks import CheckResult, matches
from .chunk import Chunk
from .project import Project

DB = "rework.db"
KEEP_DAYS = 7  # how long an open problem is followed
SKIPPED = "rework.skipped"  # a line with the day for each edit that wasn't counted because the database was busy
HOOK_SECONDS = 0.05  # how long a hook waits for the database in all; after that, this edit isn't counted
READ_SECONDS = 2  # how long a command waits that you started yourself: no agent is held up by it
MODES = ("block", "trial")
NUMBERS = (
    "edits", "checked", "first", "passed", "unchecked",  # edits
    "problems", "same_request", "later",  # distinct problems, and which were fixed when
    "requests",  # in how many of your prompts the rule was broken
)
SCHEMA = f"""
CREATE TABLE IF NOT EXISTS counts (
    day TEXT, mode TEXT, rule TEXT, agent TEXT, {", ".join(f"{n} INTEGER NOT NULL DEFAULT 0" for n in NUMBERS)},
    PRIMARY KEY (day, mode, rule, agent)
);
CREATE TABLE IF NOT EXISTS open (
    file TEXT, problem TEXT, n INTEGER, day TEXT, mode TEXT, rule TEXT, agent TEXT, request TEXT, head TEXT, seen INTEGER
);
CREATE TABLE IF NOT EXISTS broken (request TEXT, mode TEXT, rule TEXT, agent TEXT, seen INTEGER, PRIMARY KEY (request, mode, rule, agent));
CREATE TABLE IF NOT EXISTS key (value BLOB);
"""
ALL = ""  # stands for every rule of a mode together: an edit that three rules are about is still one edit


def db_path(project: Project) -> Path:
    return project.cache_dir / DB


def skipped_path(project: Project) -> Path:
    return project.cache_dir / SKIPPED


def _connect(path: Path, wait: float) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=wait, isolation_level=None)
    db.execute("PRAGMA synchronous = OFF")  # losing the last numbers in a power cut beats making the agent wait
    return db


def edited_lines(event: dict) -> tuple[list[str], list[str]] | None:
    """The lines an edit added and took away, as Claude Code reports them. None if it doesn't say."""
    answer = event.get("tool_response")
    patch = answer.get("structuredPatch") if isinstance(answer, dict) else None
    if not isinstance(patch, list) or not patch:
        return None
    lines = [str(line) for hunk in patch if isinstance(hunk, dict) for line in hunk.get("lines") or []]
    return [line[1:] for line in lines if line[:1] == "+"], [line[1:] for line in lines if line[:1] == "-"]


def record(project: Project, event: dict, rel: str, result: CheckResult, rules: Iterable[Chunk], head: str, clean: bool) -> None:
    """Add one checked edit to the numbers. ``head`` is the commit it was compared with, and ``clean`` says
    that the file is now the same as in that commit."""
    path = db_path(project)
    about = {c.id: c for c in (*result.applied, *result.unchecked)}
    if any(part.startswith("tiffinai-eval-") for part in project.root.parts):
        return  # the copies `eval outcome` makes are tests, not work
    if not about and not path.exists():
        return
    if not (project.root / rel).is_file():
        return  # it is gone, and its problems with it: nothing was got right, and nothing was fixed
    unchecked = {c.id for c in result.unchecked}
    until = time.perf_counter() + HOOK_SECONDS
    try:
        with closing(_connect(path, 0)) as db:
            _run_before(until, db, "BEGIN IMMEDIATE")  # hooks run side by side: one edit is counted as a whole, or not at all
            for statement in SCHEMA.split(";"):
                db.execute(statement)
            _count(db, event, rel, result, about, unchecked, {c.id for c in rules}, head, clean)
            _run_before(until, db, "COMMIT")  # a report may be reading
    except sqlite3.OperationalError as error:
        if "locked" not in str(error):
            raise
        if about:
            _note_skipped(project)


def _run_before(until: float, db: sqlite3.Connection, statement: str) -> None:
    """Try until then. SQLite can wait by itself, but on Windows that took twice as long as asked."""
    while True:
        try:
            db.execute(statement)
            return
        except sqlite3.OperationalError as error:
            left = until - time.perf_counter()
            if "locked" not in str(error) or left <= 0:
                raise
            time.sleep(min(left, 0.005))


def _note_skipped(project: Project) -> None:
    """Adding a line takes no lock. Two at the very same moment may become one, so it is "at least" so many."""
    try:
        with open(skipped_path(project), "a", encoding="utf-8") as fh:
            fh.write(f"{date.today().isoformat()}\n")
    except OSError:
        pass


def _count(
    db: sqlite3.Connection, event: dict, rel: str, result: CheckResult, about: dict[str, Chunk], unchecked: set[str],
    known: set[str], head: str, clean: bool,
) -> None:
    now, today = int(time.time()), date.today().isoformat()
    for table in ("open", "broken"):
        db.execute(f"DELETE FROM {table} WHERE seen < ?", (now - KEEP_DAYS * 86400,))
    row = db.execute("SELECT value FROM key").fetchone()
    key = row[0] if row else os.urandom(16)
    if not row:
        db.execute("INSERT INTO key VALUES (?)", (key,))

    def hashed(*parts: str) -> str:
        return hashlib.blake2b("\0".join(parts).encode("utf-8", "replace"), key=key, digest_size=12).hexdigest()

    def add(day: str, mode: str, rule: str, agent: str, **numbers: int) -> None:
        db.execute("INSERT OR IGNORE INTO counts (day, mode, rule, agent) VALUES (?, ?, ?, ?)", (day, mode, rule, agent))
        changes = ", ".join(f"{name} = {name} + ?" for name in numbers)
        db.execute(f"UPDATE counts SET {changes} WHERE day = ? AND mode = ? AND rule = ? AND agent = ?", (*numbers.values(), day, mode, rule, agent))

    agent = str(event.get("agent_type") or "helper")[:60] if event.get("agent_id") else "main"
    # Without the id of the prompt nobody can tell whether a fix came in the same request: then it counts as later.
    session, prompt = str(event.get("session_id") or ""), str(event.get("prompt_id") or "")
    request = ("" if prompt else "?") + hashed("request", session, prompt)
    lines = edited_lines(event)
    answer = event.get("tool_response")
    # The file was not there, so what was open in it went with the old one.
    anew = isinstance(answer, dict) and answer.get("type") == "create"

    # What each rule finds now, what it had open before, and so what is gone. "" stands for problems that name no file.
    files = {name: hashed("file", name) for name in (rel, "")}
    found: dict[str, Counter[str]] = {rule: Counter() for rule in result.problems}
    meaning: dict[str, tuple[str, str]] = {}  # what a hash stands for: known only while this runs
    for rule, problems in result.problems.items():
        for (file, text), n in problems.items():
            if file in files:
                problem = hashed("problem", rule, file, text)
                found[rule][problem] += n
                meaning[problem] = (file, text)
    rows = db.execute(
        "SELECT rowid, file, rule, problem, n, day, mode, agent, request, head FROM open WHERE file IN (?, ?) ORDER BY rowid", (*files.values(),)
    ).fetchall()
    was: Counter[tuple[str, str]] = Counter()
    for _, _, rule, problem, n, *_ in rows:
        was[rule, problem] += n
    gone = {at: max(0, n - found.get(at[0], Counter())[at[1]]) for at, n in was.items()}

    for rowid, file, rule, problem, n, day, mode, who, when, commit in rows:
        if rule in unchecked or (rule not in found and not (clean and file == files[rel])):
            continue  # nobody looked, so nothing is known
        fixed = min(n, gone[rule, problem])
        gone[rule, problem] -= fixed
        if fixed and commit == head and rule in known and not (anew and file == files[rel]):
            add(day, mode, rule, who, **{"same_request" if prompt and when == request else "later": fixed})
        if fixed == n:
            db.execute("DELETE FROM open WHERE rowid = ?", (rowid,))
        else:
            db.execute("UPDATE open SET n = ?, head = ?, seen = ? WHERE rowid = ?", (n - fixed, head, now, rowid))

    had_open = {rule for rule, _ in was}
    broke = set()
    for rule, chunk in about.items():
        if rule in unchecked:
            continue
        mode = "trial" if chunk.trial else "block"
        # A command can't be asked what it would have said before the edit.
        brought = None if chunk.command or lines is None else matches(chunk, lines[0]) - matches(chunk, lines[1])
        new = 0
        for problem, n in found[rule].items():
            file, text = meaning[problem]
            more = max(0, n - was[rule, problem])
            if brought is not None:
                more = min(more, brought[text])
            if more:
                new += more
                db.execute("INSERT INTO open VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (files[file], problem, more, today, mode, rule, agent, request, head, now))
        if new:
            broke.add(rule)
            fresh = db.execute("INSERT OR IGNORE INTO broken VALUES (?, ?, ?, ?, ?)", (request, mode, rule, agent, now)).rowcount
            add(today, mode, rule, agent, problems=new, requests=fresh)

    for mode in MODES:
        mine = {rule for rule, chunk in about.items() if chunk.trial == (mode == "trial")}
        for name, group in [(rule, {rule}) for rule in sorted(mine)] + ([(ALL, mine)] if mine else []):
            ran = group - unchecked
            first = ran == group and not ran & had_open  # partly checked is not enough to call an edit right
            add(
                today, mode, name, agent, edits=1, checked=int(bool(ran)), first=int(first),
                passed=int(first and not ran & broke), unchecked=int(bool(group & unchecked)),
            )


# --- reading it ---------------------------------------------------------------------------------------


@dataclass
class Report:
    """The numbers of one project, ready to show."""

    rows: list[dict]  # one per mode, rule and kind of agent; rule "" is all of them together
    counting: bool = True
    since: str = ""
    first_day: str = ""
    text_only: list[str] = field(default_factory=list)  # rules without a check
    skipped: int = 0  # edits that were not counted because the database was busy

    def total(self, mode: str) -> dict[str, int]:
        """Edits from the rows for all rules, where each counts once. Problems from the rows per rule.

        Here an edit is ``checked`` if every rule about it ran, ``partial`` if only some did, and ``unchecked``
        if none did. The rows hold how many had a rule that ran, and how many one that didn't."""
        out = dict.fromkeys(NUMBERS, 0)
        for row in self.rows:
            if row["mode"] == mode:
                for name in ("edits", "checked", "first", "passed", "unchecked") if row["rule"] == ALL else ("problems", "same_request", "later"):
                    out[name] += row[name]
        del out["requests"]  # one request can break two rules, so these can't be added up
        some_ran, some_did_not = out["checked"], out["unchecked"]
        out |= {
            "checked": out["edits"] - some_did_not, "partial": some_ran + some_did_not - out["edits"],
            "unchecked": out["edits"] - some_ran,
        }
        return {**out, "no_fix_seen": out["problems"] - out["same_request"] - out["later"]}

    def per_rule(self, mode: str) -> list[dict]:
        rows = [{**r, "no_fix_seen": r["problems"] - r["same_request"] - r["later"]} for r in self.rows if r["mode"] == mode and r["rule"] != ALL]
        return sorted(rows, key=lambda r: (-r["problems"], -r["edits"], r["rule"], r["agent"]))

    @property
    def recurring(self) -> list[dict]:
        """What the same kind of agent broke in more than one of your prompts."""
        rows = [r for mode in MODES for r in self.per_rule(mode) if r["requests"] > 1]
        return sorted(rows, key=lambda r: (-r["requests"], -r["problems"], r["rule"], r["agent"]))

    @property
    def unchecked(self) -> list[dict]:
        rows = [r for mode in MODES for r in self.per_rule(mode) if r["unchecked"]]
        return sorted(rows, key=lambda r: (-r["unchecked"], r["rule"], r["agent"]))

    def to_dict(self) -> dict:
        return {
            "counting": self.counting, "since": self.since, "first_day": self.first_day,
            **{mode: {"total": self.total(mode), "rules": self.per_rule(mode)} for mode in MODES},
            "recurring": self.recurring, "unchecked": self.unchecked, "text_only": self.text_only, "skipped": self.skipped,
        }

    def render(self) -> str:
        lines = [] if self.counting else ["Counting is off, so nothing new is added. Turn it on with: tiffinai settings rework on", ""]
        if not self.rows:
            period = f" since {self.since}" if self.since else " yet"
            lines.append(f"No edits counted{period}. They are counted when Claude Code edits a file that a rule with a check is about.")
            return "\n".join([*lines, *self._text_only()])
        lines.append(f"Claude Code's edits and this project's rules, from {max(self.first_day, self.since)}.")
        for mode, title in zip(MODES, ("Rules that block", "Rules on trial (they block nothing, and the agent is not told to fix them)")):
            if not (rules := self.per_rule(mode)):
                continue
            t = self.total(mode)
            lines += [
                "", title, f"  edits they are about       {t['edits']:>6,}", f"    checked by all of them   {t['checked']:>6,}",
                f"    only some rules ran      {t['partial']:>6,}", f"    not checked              {t['unchecked']:>6,}",
                f"  first attempts             {t['first']:>6,}  (of the edits checked by all)",
                f"    right straight away      {t['passed']:>6,}{share(t['passed'], t['first'])}", f"  problems                   {t['problems']:>6,}",
                f"    fixed in the same request{t['same_request']:>6,}", f"    fixed later              {t['later']:>6,}",
                f"    no fix seen              {t['no_fix_seen']:>6,}", "",
            ]
            width = max(len("rule, agent"), *(len(f"{r['rule']}, {r['agent']}") for r in rules))
            lines.append(f"  {'rule, agent':<{width}}  edits  first attempts right  problems  same request  later  no fix seen")
            for r in rules:
                right = f"{r['passed']} of {r['first']}" if r["first"] else "-"
                lines.append(
                    f"  {r['rule'] + ', ' + r['agent']:<{width}}  {r['edits']:>5}  {right:>20}  {r['problems']:>8}  "
                    f"{r['same_request']:>12}  {r['later']:>5}  {r['no_fix_seen']:>11}"
                )
        if self.recurring:
            lines += ["", "Broken in more than one request:"]
            lines += [f"  {r['rule']}, {r['agent']}{' (on trial)' if r['mode'] == 'trial' else ''}: in {r['requests']} requests, {r['problems']} problems" for r in self.recurring]
        if self.unchecked:
            lines += ["", "Not checked, and not counted as right. `tiffinai check` says why:"]
            lines += [f"  {r['rule']}, {r['agent']}: {r['unchecked']} of {r['edits']} edits" for r in self.unchecked]
        if self.skipped:
            were = "edit was" if self.skipped == 1 else "edits were"
            lines += ["", f"At least {self.skipped} {were} not counted, because the numbers were in use at that moment."]
        return "\n".join([*lines, *self._text_only(), "", NOTE])

    def _text_only(self) -> list[str]:
        n = len(self.text_only)
        return ["", f"Nothing is known about {n} rule{'' if n == 1 else 's'} without a check: {', '.join(self.text_only[:8])}{', ...' if n > 8 else ''}."] if n else []


NOTE = (
    "These are counts, not savings. Only edits made with Claude Code's edit tools are seen: a fix made by a shell command or by\n"
    "you shows up at the agent's next edit of that file, and a problem that was committed counts as \"no fix seen\"."
)


def share(part: int, whole: int) -> str:
    """A percentage, once there is enough to take one of."""
    return f"  ({100 * part / whole:.0f}%)" if whole >= 10 else ""


def _open_to_read(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=READ_SECONDS)


def _skipped_days(project: Project) -> list[str]:
    try:
        return skipped_path(project).read_text(encoding="utf-8").split()
    except OSError:
        return []


def load(project: Project, since: str = "", counting: bool = True, rules: Iterable[Chunk] = ()) -> Report:
    report = Report([], counting, since, text_only=sorted(c.id for c in rules if not c.enforced))
    report.skipped = sum(day >= since for day in _skipped_days(project))
    if not db_path(project).exists():
        return report
    sums = ", ".join(f"SUM({n})" for n in NUMBERS)
    with closing(_open_to_read(db_path(project))) as db:
        rows = db.execute(f"SELECT mode, rule, agent, {sums} FROM counts WHERE day >= ? GROUP BY mode, rule, agent", (since,)).fetchall()
        report.first_day = db.execute("SELECT MIN(day) FROM counts").fetchone()[0] or ""
    report.rows = [dict(zip(("mode", "rule", "agent", *NUMBERS), row)) for row in rows]
    return report


def stored(project: Project) -> dict:
    """Every single thing that is kept for this project."""
    path = db_path(project)
    tables: dict[str, list[dict]] = {}
    if path.exists():
        with closing(_open_to_read(path)) as db:
            for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name").fetchall():
                rows = db.execute(f"SELECT * FROM {name}")
                columns = [c[0] for c in rows.description]
                tables[name] = [{k: v.hex() if isinstance(v, bytes) else v for k, v in zip(columns, row)} for row in rows]
    return {"file": str(path), "tables": tables, "skipped": _skipped_days(project)}


def delete(project: Project) -> bool:
    """Remove all of it. Returns whether there was anything."""
    path = db_path(project)
    if not path.exists() and not skipped_path(project).exists():
        return False
    try:
        skipped_path(project).unlink(missing_ok=True)
    except OSError:
        pass
    try:
        path.unlink(missing_ok=True)
    except PermissionError:  # Windows, while a hook has it open: empty it instead
        with closing(_connect(path, READ_SECONDS)) as db:
            for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
                db.execute(f"DELETE FROM {name}")
            db.execute("VACUUM")
    for left in (f"{DB}-journal", f"{DB}-wal", f"{DB}-shm"):
        path.with_name(left).unlink(missing_ok=True)
    return True
