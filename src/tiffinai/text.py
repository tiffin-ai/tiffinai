"""Text helpers: token estimates, search terms and glob matching."""

from __future__ import annotations

import math
import re
from functools import lru_cache

STOPWORDS = frozenset(
    """a an and are as at be but by can do does for from has have how i if in into is it its
    let me my no not of on or our please should so than that the their them then there these
    they this to up us use using was we what when where which while who why will with would you
    your add make fix change update new get set all any some also just need want
    wrong broken bug bugs issue issues problem works working instead sure there here
    jira ticket tickets task tasks todo remaining start continue""".split()
    # The last line is words about the process of working, never about what the code does.
)

_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def estimate_tokens(text: str) -> int:
    """Rough token count (about 4 characters per token). Good enough for budgeting."""
    return math.ceil(len(text) / 4) if text else 0


def terms(text: str, min_len: int = 2) -> list[str]:
    """Lowercased search terms, with camelCase and snake_case split, stopwords removed."""
    out: list[str] = []
    seen: set[str] = set()
    for word in _WORD.findall(text):
        parts = [word] + _CAMEL.sub(" ", word).replace("_", " ").split()
        for part in parts:
            t = part.lower()
            if len(t) >= min_len and t not in STOPWORDS and t not in seen:
                seen.add(t)
                out.append(t)
    return out


def identifiers(text: str) -> list[str]:
    """Words in the task text that look like code names (for code search)."""
    found: list[str] = []
    for word in _WORD.findall(text):
        looks_like_code = "_" in word or _CAMEL.search(word) or (len(word) >= 5 and word.lower() not in STOPWORDS)
        if looks_like_code and word not in found:
            found.append(word)
    return found


# Words of a conversation rather than of a change: "keep going", "carry on", "do the above", "make it better".
# A task with nothing but these (and stopwords) gives the map nothing to go on, so it adds none.
VAGUE = frozenset("""
    keep going carry above below better proceed next one finish parts ok okay go ahead yes please again more rest
    same work working done good nice thanks now then try retry resume start stuff thing things everything all
    previous last earlier mentioned said doing get got sure alright right let lets step steps
""".split())


def has_substance(task: str) -> bool:
    """Whether a task names something to look for, not only how the conversation goes on."""
    return bool(set(terms(task)) - VAGUE)


def shares_enough(task: str, text: str, title: str) -> bool:
    """Whether a past change (or a rule) is really about the task: it shares two different words
    with it, or one word that is in its title (a commit's subject line and file names, a rule's
    description and id). One word buried in a long body, like a ticket mention, is not a match;
    this is what keeps a vague prompt from getting a map full of guesses."""
    wanted = set(terms(task))
    in_title = wanted & set(terms(title))
    return bool(in_title) or len(wanted & (set(terms(text)) | in_title)) >= 2


def fts_query(text: str) -> str:
    """Build a safe SQLite FTS5 query: quoted terms joined by OR."""
    ts = terms(text)
    return " OR ".join(f'"{t}"' for t in ts)


@lru_cache(maxsize=512)
def _glob_regex(pattern: str) -> re.Pattern[str]:
    i, out = 0, []
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
            continue
        if pattern.startswith("**", i):
            out.append(".*")
            i += 2
            continue
        if c == "*":
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c == "{":
            end = pattern.find("}", i)
            if end == -1:
                out.append(re.escape(c))
            else:
                options = pattern[i + 1 : end].split(",")
                out.append("(?:" + "|".join(re.escape(o) for o in options) + ")")
                i = end
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("^" + "".join(out) + "$")


def glob_match(path: str, pattern: str) -> bool:
    """Match a POSIX path against a glob that supports **, *, ? and {a,b}."""
    path = _strip_dot_slash(path.replace("\\", "/"))
    pattern = _strip_dot_slash(pattern.replace("\\", "/"))
    return bool(_glob_regex(pattern).match(path))


def _strip_dot_slash(p: str) -> str:
    while p.startswith("./"):
        p = p[2:]
    return p


def any_glob(path: str, patterns: list[str]) -> bool:
    return any(glob_match(path, p) for p in patterns)
