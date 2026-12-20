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

from .text import VAGUE, any_glob, has_substance, terms

TIERS = ("trivial", "simple", "standard", "complex", "critical", "unknown")
ORDER = {"trivial": 0, "simple": 1, "standard": 2, "complex": 3}

# What the words of a task say about its size. A word counts once; several kinds can match.
INTENTS: dict[str, tuple[str, frozenset[str]]] = {
    "wording": ("trivial", frozenset(
        "typo typos spelling misspelling misspelled misspelt grammar grammatical punctuation wording whitespace rename "
        "capitalize capitalise capitalization capitalisation".split())),
    # Changing text that is already there: a label, a string, a year.
    "text": ("trivial", frozenset("label labels string strings text tooltip heading copy copyright year blank greeting".split())),
    "docs": ("simple", frozenset("readme docs documentation document docstring docstrings changelog comment comments link links".split())),
    # Tidying that changes no behaviour.
    "cleanup": ("simple", frozenset(
        "unused lint linting hint hints annotation annotations gitignore indentation log logging formatting".split())),
    "version": ("simple", frozenset("bump version dependency dependencies".split())),
    "tests": ("simple", frozenset("test tests unittest unittests spec specs coverage assertion".split())),
    "feature": ("standard", frozenset(
        "implement endpoint endpoints pagination paginate crud feature field fields validation validate form page "
        "filter filtering sort sorting api option flag".split())),
    "bug": ("standard", frozenset("bug bugs broken error errors exception crash crashes wrong incorrect regression".split())),
    "restructure": ("complex", frozenset(
        "refactor refactoring restructure redesign rearchitect architecture rewrite decouple extract modularize "
        "migrate monolith monolithic".split())),
    "investigate": ("complex", frozenset(
        "race deadlock concurrency concurrent thread threads threading intermittent intermittently flaky leak leaks "
        "performance optimize optimise slow faster latency throughput memory distributed transaction transactions "
        "investigate diagnose debug consistency consistent inconsistent replica replicas replication invalidation".split())),
    # Work that reaches across a code base, whatever it is.
    "breadth": ("complex", frozenset("across everywhere codebase throughout".split())),
}
# Words that make a task sensitive. Several are only sensitive with another word ("delete" with data).
RISKS: dict[str, frozenset[str]] = {
    "authentication": frozenset(
        "auth authentication authenticate login logout signin signup sso oauth saml mfa 2fa totp jwt csrf xss session sessions "
        "token tokens cookie cookies".split()),
    "authorization": frozenset("authorization authorize permission permissions role roles rbac acl access".split()),
    "payments": frozenset("payment payments billing charge charges refund refunds invoice invoices stripe paypal checkout subscription".split()),
    "secrets": frozenset("secret secrets credential credentials password passwords apikey key keys certificate certificates".split()),
    "cryptography": frozenset("crypto cryptography encrypt encryption decrypt decryption signing hash hashing cipher".split()),
    "production": frozenset("production prod deploy deployment infrastructure terraform kubernetes k8s helm".split()),
    "personal data": frozenset("gdpr pii privacy personal".split()),
}
DELETING = frozenset("delete deletes deletion deleting purge purges truncate truncates drop drops dropping wipe wipes erase destroy".split())
DATA = frozenset("data database table tables column columns record records rows users accounts migration migrations".split())
# Narrow words, sensitive only beside a clearly sensitive one: "session timeout in the UI" is not, "session
# password" is.
WEAK = frozenset({"session", "sessions", "access", "key", "keys", "role", "roles", "personal", "hash", "hashing", "subscription",
                  "checkout", "token", "tokens", "cookie", "cookies"})
# Signing in, written as two words: "sign in", "logged-in", "log out".
SIGNING_IN = re.compile(r"\b(?:log(?:ged|s)?|sign(?:ed|s)?)[- ]?(?:in|out|up|on)\b", re.I)
# What a task is about, when that keeps it small whatever verbs come with it: "fix the README typo".
SMALL_SUBJECTS = ("wording", "text", "docs", "cleanup", "tests")
BIG = ("restructure", "investigate", "breadth")
# Adding something new: then a feature word outweighs a small subject ("add a title field to the API").
ADDING = frozenset("add adds adding implement introduce create build support".split())
# Words that say what to do but not to what: a task of only these is unclear.
GENERIC = frozenset("""
    fix fixes fixed resolve make do does doesn doesnt don dont isn isnt can could would you we me it this that these
    those something somethings anything issue issues problem problems implementation remaining work works working
    look looking check better same before wrong broken off up clean what discussed thing things code app stuff
    please help need want wanted just
""".split())
DOC_FILES = (".md", ".rst", ".txt", ".adoc")
PATH = re.compile(r"(?<![\w.])(?:[\w.-]+/)+[\w.-]+|\b[\w-]+\.(?:py|ts|tsx|js|jsx|go|rb|php|java|kt|rs|cs|md|yml|yaml|toml|json|sql)\b")
DEFAULT_PROTECTED = ("**/auth/**", "**/authentication/**", "**/payments/**", "**/billing/**", "**/security/**", "**/secrets/**")
# An instruction about what not to edit: its words don't describe the work ("fix the typo; don't touch auth").
# Only that: "without authentication" or "users don't need to log in" describe the bug, and stay.
NEGATED = re.compile(
    r"\b(?:(?:do not|don'?t|dont|never)\s+(?:touch|change|modify|edit|alter|rewrite|refactor|update)"
    r"|without\s+(?:touching|changing|modifying|editing|altering|rewriting|refactoring|updating|breaking))\b[^.;:,\n]*"
    r"|\bleave\b[^.;:,\n]*?\b(?:alone|as (?:it )?is|untouched|unchanged)\b", re.I)
# Any negated clause, for a model's name only: "don't use Opus" names no model to keep. Never used for risk.
NOT_THIS = re.compile(r"\b(?:do not|don'?t|dont|never|without)\b[^.;:,\n]*", re.I)
# A secret named in two words: "API key", "access token", "private key".
SECRET_PHRASE = re.compile(r"\b(?:api|access|secret|private|signing|auth)[ _-]?(?:key|keys|token|tokens)\b", re.I)
# Where one request holds several: sentences, semicolons, "and then", "also", or "and" before a new verb.
PARTS = re.compile(
    r"[.;\n]\s+|[;\n]|,?\s+(?:and then|then|also|and also)\s+|,?\s+and\s+(?=(?:fix|add|implement|refactor|update|remove|"
    r"rename|investigate|delete|change|write|migrate|rewrite|create|move|introduce|make|replace|deploy)\b)", re.I)
# A model the user asked for by name: their choice, kept.
MODEL_WORDS = re.compile(r"\b(?:opus|sonnet|haiku|fable|gpt-?\d[\w.-]*|gemini|codex-\w+|o\d(?:-mini)?)\b", re.I)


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
    files: list[str] = field(default_factory=list)  # the task's own: named by it, or already edited this session
    rules: int = 0  # rules for those files
    reasons: list[str] = field(default_factory=list)
    predicted: list[str] = field(default_factory=list)  # the map's guesses: shown, never a measure of size
    asked_model: str = ""  # a model the task names: the user's choice, kept
    dimensions: dict = field(default_factory=dict)  # each judged on its own; see ``_dimensions``

    def to_json(self) -> dict:
        return {
            "tier": self.tier, "certainty": self.certainty, "risks": self.risks, "relevant_files": len(self.files),
            "predicted_files": len(self.predicted), "rules": self.rules, "asked_model": self.asked_model or None,
            "dimensions": self.dimensions,
            "signals": [{"name": s.name, "suggests": s.tier, "detail": s.detail} for s in self.signals],
            "reasons": self.reasons,
        }


def words(task: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", task.lower()))


def named_files(task: str) -> list[str]:
    return list(dict.fromkeys(m.group(0).strip("./") for m in PATH.finditer(task)))


def parts(task: str) -> list[str]:
    """The requests in a task, with what it says not to do taken out: "fix the typo; don't touch auth" is one
    request, about a typo."""
    kept = NEGATED.sub(" ", task)
    return [p.strip() for p in PARTS.split(kept) if p and p.strip()] or [kept.strip()]


def is_unclear(task: str, files: list[str] = ()) -> bool:
    """Whether a task says what to do to nothing in particular ("fix it", "resolve the issue", "something is wrong
    with checkout"). Only narrow words that may or may not be sensitive don't make it clear."""
    if files or not has_substance(task):
        return not files
    concrete = set(terms(NEGATED.sub(" ", task))) - VAGUE - GENERIC
    return not (concrete - WEAK)


def _size(found: set[str], doc_files: bool) -> tuple[str | None, list[Signal]]:
    """What one request's words say about its size: a tier, or None when they say nothing."""
    signals = [Signal(name, tier, ", ".join(sorted(found & vocabulary)[:4]))
               for name, (tier, vocabulary) in INTENTS.items() if found & vocabulary]
    kinds = {s.name for s in signals}
    if doc_files and not kinds & {"wording", "text", "docs"}:
        signals.append(Signal("docs", "simple", "names only documentation files"))  # whatever the language
        kinds.add("docs")
    if not signals:
        return None, []
    subject = next((k for k in SMALL_SUBJECTS if k in kinds), None)
    adds_feature = "feature" in kinds and bool(found & ADDING)
    if subject and not kinds & set(BIG) and not adds_feature:
        # What the task is about keeps it small: "fix the README typo", "add a test for the total".
        tier = INTENTS[subject][0]
        if subject == "tests" and "feature" in kinds:
            tier = "standard"
    elif subject in ("wording", "text", "docs") and kinds & set(BIG):
        tier = "standard"  # writing about a refactor is not one: "update the README to mention the refactor"
    else:
        size = max(ORDER[s.tier] for s in signals if s.tier in ORDER)
        tier = next(t for t, n in ORDER.items() if n == size)
    return tier, signals


def _dimensions(tier: str, signals: list[Signal], risks: list[str], files: list[str], predicted: list[str],
                unclear: bool, several: bool) -> dict:
    """The things a task's difficulty is made of, judged one by one, so that one doesn't stand in for another: a
    big repository is not a hard task, and many predicted files are not files to change."""
    kinds = {s.name for s in signals}
    return {
        "intent": sorted(kinds - {"spread", "several files", "many rules", "failed before"}) or ["unstated"],
        "scope": "named or edited files" if files else "predicted files only" if predicted else "not stated",
        "implementation": tier if tier in ORDER else "unknown",
        "reasoning": "high" if kinds & set(BIG) or "failed before" in kinds else "low" if tier in ("trivial", "simple") else "medium",
        "risk": "sensitive" if risks else "none found",
        "ambiguity": "high" if unclear else "medium" if several else "low",
        "context_files": len(files) or min(len(predicted), 5),
        "verification": "none" if tier == "trivial" else "tests" if tier in ("simple", "standard") else "tests and review",
    }


def assess(
    task: str, files: list[str] = (), rules: int = 0, protected: list[str] = DEFAULT_PROTECTED,
    attempts_failed: int = 0, predicted: list[str] = (),
) -> Assessment:
    """``files``: what the task itself is about: files it names, and files this session already changed.
    ``predicted``: the map's guesses from history. They are shown and can make a task sensitive when the task names
    no files of its own, but they never make it bigger: a file that often changed with README.md doesn't need
    changing to fix a typo. ``rules``: how many rules apply to ``files``. ``protected``: globs the user wants
    treated as sensitive. ``attempts_failed``: earlier tries that failed.

    Signals count in this order: a model the task names, sensitive words and protected paths, what the task says
    (each request in it on its own, without what it says not to do), its own files, then guesses."""
    files, predicted = list(files), [f for f in predicted if f not in files]
    asked = MODEL_WORDS.search(NOT_THIS.sub(" ", task))
    if is_unclear(task, files):
        return Assessment("unknown", "high", reasons=["The task doesn't say what to change; it only says to go on or to fix something."],
                          files=files, predicted=predicted, asked_model=asked.group(0) if asked else "",
                          dimensions=_dimensions("unknown", [], [], files, predicted, True, False))
    requests = parts(task)
    found = set().union(*(words(p) for p in requests))
    named = [f for f in files if f in named_files(task)]

    risks = []
    clearly = found & frozenset().union(*RISKS.values()) - WEAK  # sensitive words that are sensitive alone
    for name, vocabulary in RISKS.items():
        hit = found & vocabulary
        # A narrow word ("session", "key") counts only beside a clearly sensitive one ("session password"), or
        # beside another narrow one of the same kind ("session token").
        if hit - WEAK or (hit and clearly) or len(hit) >= 2:
            risks.append(name)
    if "authentication" not in risks and any(SIGNING_IN.search(p) for p in requests):
        risks.append("authentication")
    if "secrets" not in risks and any(SECRET_PHRASE.search(p) for p in requests):
        risks.append("secrets")
    if found & DELETING and found & DATA:
        risks.append("deleting data")
    if any(any_glob(f, list(protected)) for f in files):
        risks.append("protected path")
    elif not named and any(any_glob(f, list(protected)) for f in predicted):
        risks.append("protected path (predicted)")  # the task names nothing, so its guesses are taken seriously

    signals: list[Signal] = []
    sizes = []
    for request in requests:
        own = [f for f in named_files(request) if f in named]
        size, said = _size(words(request), bool(own) and all(f.lower().endswith(DOC_FILES) for f in own))
        signals += [s for s in said if s.name not in {x.name for x in signals}]
        if size:
            sizes.append(size)
    if attempts_failed:
        signals.append(Signal("failed before", "complex", f"{attempts_failed} earlier attempt(s)"))
        sizes.append("complex")
    folders = {f.split("/")[0] for f in files if "/" in f}
    if len(files) >= 6 or len(folders) >= 3:
        signals.append(Signal("spread", "complex", f"{len(files)} files in {len(folders)} folders"))
        sizes.append("complex")
    elif len(files) >= 3:
        signals.append(Signal("several files", "standard", f"{len(files)} files"))
        sizes.append("standard")
    if rules >= 5:
        signals.append(Signal("many rules", "standard", f"{rules} rules apply"))
        sizes.append("standard")

    reasons = []
    if asked:
        reasons.append(f"The task names a model ({asked.group(0)}): that choice is yours.")
    if risks:
        tier = "critical"
        reasons.append(f"Sensitive: {', '.join(risks)}.")
    elif sizes:
        tier = max(sizes, key=ORDER.__getitem__)
    else:
        tier = "standard"
        reasons.append("Nothing in the task says how big it is, so it is taken as standard.")
    if len(requests) > 1:
        reasons.append(f"{len(requests)} requests in one task: sized by the biggest.")
    for s in signals:
        reasons.append(f"{s.name.capitalize()} ({s.detail}) suggests {s.tier}.")
    if files:
        reasons.append(f"{len(files)} file(s) of the task's own, {rules} rule(s) for them.")
    if predicted:
        reasons.append(f"{len(predicted)} file(s) predicted from history: shown, not counted towards size.")
    agree = sum(1 for s in signals if s.tier == tier) + (len(risks) if tier == "critical" else 0)
    certainty = "high" if agree >= 2 else "medium" if agree == 1 else "low"
    return Assessment(tier, certainty, signals, risks, files, rules, reasons, predicted, asked.group(0) if asked else "",
                      _dimensions(tier, signals, risks, files, predicted, False, len(requests) > 1))


def assess_in(project, index, task: str, protected: list[str], use_map: bool = True, edited: list[str] = ()) -> Assessment:
    """``assess`` with what the project knows: files the task names and files this session edited (the task's
    own), the map's best guesses if ``use_map`` (predicted), and the rules for the task's own files."""
    files = [f for f in named_files(task) if (project.root / f).is_file()]
    files += [rel for rel in (project.rel(f) for f in edited) if rel not in files]  # what this session already changed
    predicted: list[str] = []
    if use_map and has_substance(task):
        from .history import task_map

        predicted = [e.path for e in task_map(project, index, task, k=5, edited=list(edited)) if e.path not in files]
    rules = sum(1 for c in index.all_chunks() if c.paths and any(any_glob(f, c.paths) for f in files))
    return assess(task, files, rules, protected, predicted=predicted)
