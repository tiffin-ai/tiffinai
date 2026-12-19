"""How much a task is likely to take, worked out on this computer: from its words, the files it names or the map
predicts, the rules that apply to them and the paths the user protects. No model is asked, and nothing leaves
the computer.

The answer is one of six tiers, with the signals behind it and a certainty. The certainty says how many signals
agreed: it is a heuristic, not a measured probability. A task that touches something sensitive (sign-in,
payments, deleting data, secrets, production) is "critical", whatever its length: a short prompt is not a small
task. A task with nothing to go on is "unknown".
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .text import any_glob, has_substance

TIERS = ("trivial", "simple", "standard", "complex", "critical", "unknown")
ORDER = {"trivial": 0, "simple": 1, "standard": 2, "complex": 3}

# What the words of a task say about its size. A word counts once; several kinds can match.
INTENTS: dict[str, tuple[str, frozenset[str]]] = {
    "wording": ("trivial", frozenset("typo typos spelling misspelling misspelled grammar punctuation wording whitespace rename".split())),
    "docs": ("simple", frozenset("readme docs documentation docstring docstrings changelog comment comments link links".split())),
    "version": ("simple", frozenset("bump version dependency dependencies".split())),
    "tests": ("simple", frozenset("test tests unittest unittests spec specs coverage".split())),
    "feature": ("standard", frozenset(
        "implement endpoint endpoints pagination paginate crud feature field fields validation validate form page "
        "filter filtering sort sorting api option flag".split())),
    "bug": ("standard", frozenset("bug bugs broken error errors exception crash crashes wrong incorrect regression".split())),
    "restructure": ("complex", frozenset(
        "refactor refactoring restructure redesign rearchitect architecture rewrite decouple extract modularize".split())),
    "investigate": ("complex", frozenset(
        "race deadlock concurrency concurrent thread threads threading intermittent flaky leak leaks performance "
        "optimize optimise slow distributed transaction transactions investigate diagnose debug consistency".split())),
}
# Words that make a task sensitive. Several are only sensitive with another word ("delete" with data).
RISKS: dict[str, frozenset[str]] = {
    "authentication": frozenset("auth authentication authenticate login logout signin sso oauth saml mfa 2fa session sessions".split()),
    "authorization": frozenset("authorization authorize permission permissions role roles rbac acl access".split()),
    "payments": frozenset("payment payments billing charge charges refund refunds invoice invoices stripe paypal checkout subscription".split()),
    "secrets": frozenset("secret secrets credential credentials password passwords apikey key keys certificate certificates".split()),
    "cryptography": frozenset("crypto cryptography encrypt encryption decrypt decryption signing hash hashing cipher".split()),
    "production": frozenset("production prod deploy deployment infrastructure terraform kubernetes k8s helm".split()),
    "personal data": frozenset("gdpr pii privacy personal".split()),
}
DELETING = frozenset("delete deletion deleting purge truncate drop wipe erase destroy".split())
DATA = frozenset("data database table tables column columns record records rows users accounts migration migrations".split())
# Narrow words, sensitive only beside a clearly sensitive one: "session timeout in the UI" is not, "session
# password" is.
WEAK = frozenset({"session", "sessions", "access", "key", "keys", "role", "roles", "personal", "hash", "hashing", "subscription", "checkout"})
# What a task is about, when that keeps it small whatever verbs come with it: "fix the README typo".
SMALL_SUBJECTS = ("wording", "docs", "tests")
BIG = ("restructure", "investigate")
PATH = re.compile(r"(?<![\w.])(?:[\w.-]+/)+[\w.-]+|\b[\w-]+\.(?:py|ts|tsx|js|jsx|go|rb|php|java|kt|rs|cs|md|yml|yaml|toml|json|sql)\b")
DEFAULT_PROTECTED = ("**/auth/**", "**/authentication/**", "**/payments/**", "**/billing/**", "**/security/**", "**/secrets/**")


@dataclass
class Signal:
    name: str  # what was seen
    tier: str  # what it suggests
    detail: str = ""


@dataclass
class Assessment:
    tier: str
    certainty: str  # "low", "medium" or "high": how many signals agreed, not a probability
    signals: list[Signal] = field(default_factory=list)
    risks: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)  # named by the task, or near the top of the map
    rules: int = 0  # rules for those files
    reasons: list[str] = field(default_factory=list)

    def to_json(self) -> dict:
        return {
            "tier": self.tier, "certainty": self.certainty, "risks": self.risks, "relevant_files": len(self.files),
            "rules": self.rules, "signals": [{"name": s.name, "suggests": s.tier, "detail": s.detail} for s in self.signals],
            "reasons": self.reasons,
        }


def words(task: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", task.lower()))


def named_files(task: str) -> list[str]:
    return list(dict.fromkeys(m.group(0).strip("./") for m in PATH.finditer(task)))


def assess(
    task: str, files: list[str] = (), rules: int = 0, protected: list[str] = DEFAULT_PROTECTED,
    attempts_failed: int = 0,
) -> Assessment:
    """``files``: what the task is likely to touch (named, predicted). ``rules``: how many rules apply to them.
    ``protected``: globs the user wants treated as sensitive. ``attempts_failed``: earlier tries that failed."""
    found = words(task)
    if not has_substance(task) and not files:
        return Assessment("unknown", "high", reasons=["The task names nothing to look for; it only says to go on."])
    signals: list[Signal] = []
    for name, (tier, vocabulary) in INTENTS.items():
        if hit := sorted(found & vocabulary):
            signals.append(Signal(name, tier, ", ".join(hit[:4])))

    risks = []
    clearly = found & frozenset().union(*RISKS.values()) - WEAK  # sensitive words that are sensitive alone
    for name, vocabulary in RISKS.items():
        hit = found & vocabulary
        # A narrow word ("session", "key") counts only beside a clearly sensitive one ("session password").
        if hit - WEAK or (hit and clearly):
            risks.append(name)
    if found & DELETING and found & DATA:
        risks.append("deleting data")
    guarded = [f for f in files if any_glob(f, list(protected))]
    if guarded:
        risks.append("protected path")
    if attempts_failed:
        signals.append(Signal("failed before", "complex", f"{attempts_failed} earlier attempt(s)"))

    folders = {f.split("/")[0] for f in files if "/" in f}
    if len(files) >= 6 or len(folders) >= 3:
        signals.append(Signal("spread", "complex", f"{len(files)} files in {len(folders)} folders"))
    elif len(files) >= 3:
        signals.append(Signal("several files", "standard", f"{len(files)} files"))
    if rules >= 5:
        signals.append(Signal("many rules", "standard", f"{rules} rules apply"))

    reasons = []
    if risks:
        tier = "critical"
        reasons.append(f"Sensitive: {', '.join(risks)}.")
    elif signals:
        kinds = {s.name for s in signals}
        subject = next((k for k in SMALL_SUBJECTS if k in kinds), None)
        if subject and not kinds & set(BIG) and not kinds & {"spread", "failed before"}:
            # What the task is about keeps it small: "fix the README typo", "add a test for the total".
            tier = INTENTS[subject][0]
            if subject == "tests" and "feature" in kinds:
                tier = "standard"
        elif subject in ("wording", "docs") and kinds & set(BIG) and not kinds & {"spread", "failed before"}:
            tier = "standard"  # writing about a refactor is not one: "update the README to mention the refactor"
        else:
            size = max(ORDER[s.tier] for s in signals)
            tier = next(t for t, n in ORDER.items() if n == size)
    else:
        tier = "standard"
        reasons.append("Nothing in the task says how big it is, so it is taken as standard.")
    for s in signals:
        reasons.append(f"{s.name.capitalize()} ({s.detail}) suggests {s.tier}.")
    if files:
        reasons.append(f"{len(files)} relevant file(s), {rules} rule(s) for them.")
    agree = sum(1 for s in signals if s.tier == tier) + (len(risks) if tier == "critical" else 0)
    certainty = "high" if agree >= 2 else "medium" if agree == 1 else "low"
    return Assessment(tier, certainty, signals, risks, list(files), rules, reasons)


def assess_in(project, index, task: str, protected: list[str], use_map: bool = True, edited: list[str] = ()) -> Assessment:
    """``assess`` with what the project knows: files the task names, the map's best guesses if ``use_map``, and
    the rules for those files."""
    files = [f for f in named_files(task) if (project.root / f).is_file()]
    files += [rel for rel in (project.rel(f) for f in edited) if rel not in files]  # what this session already changed
    if use_map and has_substance(task):
        from .history import task_map

        files += [e.path for e in task_map(project, index, task, k=5, edited=list(edited)) if e.path not in files]
    rules = sum(1 for c in index.all_chunks() if c.paths and any(any_glob(f, c.paths) for f in files))
    return assess(task, files, rules, protected)
