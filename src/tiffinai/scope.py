"""Which of the files a rule names is it about?

"Hooks (`hooks.py`) must never raise" is about hooks.py. "Every change needs a test; `conftest.py` has a
fixture" is about every change, and only mentions conftest.py. Scoped to the files it mentions, a rule would
come when somebody opens an example and stay away when it is needed.

There is no model here to understand a sentence, so a file counts as governed only in a few plain forms:

- it is what the sentence is about: "Sessions (X) must expire", "Everything in X returns JSON", "X: keep it sorted"
- it says when the rule applies: "In X, ...", "When you change X, ..."
- it must be left alone: "Never edit X by hand"

Everything else is a mention. That misses some rules that do govern a file, and the import says which to look at.
"""

from __future__ import annotations

import re

START, END = "\ue000", "\ue001"  # around the number of a file, which stands for its name in the text
_FILE = f"{START}\\d+{END}"
_FILES = rf"(?P<files>{_FILE}(?:(?:\s*,\s*(?:and |or )?|\s+(?:and|or|&)\s+){_FILE})*)"
_KIND = r"(?:\s+(?:files?|modules?|folders?|director(?:y|ies)|packages?))?"
_IN = r"(?:in|inside|under|within|throughout)"
_EDIT = r"(?:edit|chang|modify|modif|touch|renam|delet|mov|rewrit|reformat)(?:e|y|ing|ying)?"

# What an obligation or a plain statement about the subject starts with...
_SAYS = (
    r"(?:must|should|shall|cannot|can't|can only|may only|may not|needs? to|has to|have to|never|always|do not|don't|does not|doesn't"
    r"|is|are|stays?|remains?)\b"
    # ...unless it is about putting the file to use, or says what can be found there.
    r"(?!\s+(?:\w+\s+){0,2}?(?:used|reused|preferred|called|run|imported|followed|consulted|read|copied|extended|passed|applied|involved)\b)"
    r"(?!\s+(?:an?|the|for|where|how|what|here|there|in)\b)"
)
# In front of the file, these make it something other than the subject.
_BEFORE = rf"(?:[^\s{START}(:]+\s+){{0,4}}?"
_NOT_A_SUBJECT = rf"(?!{_BEFORE}(?:that|sure|if|when|unless|until|because|while|so|as|like|with|use|check|ensure|see|look|how|where|why)\s)"
_REUSED = rf"(?!{_BEFORE}(?:helpers?|util\w*|fixtures?|factor(?:y|ies)|samples?|templates?)\b)"
_WORDS = r"(?:[^\s:,()]+\s+){1,4}"

_LABEL = re.compile(rf"^{_NOT_A_SUBJECT}(?:{_WORDS}\(|\()?{_FILES}\)?{_KIND}\s*:(?:\s|$)", re.IGNORECASE)
_GOVERNS = [re.compile(form, re.IGNORECASE) for form in (
    # X must ...; the X folder is ...
    rf"^(?:(?:the|our|all|every|each|any|both|only|files?|modules?|folders?)\s+)*{_FILES}{_KIND}\s+{_SAYS}",
    # Sessions (X) must ...; amounts in X are ...
    rf"^{_NOT_A_SUBJECT}{_REUSED}{_WORDS}(?:\({_FILES}\)|{_IN}\s+(?:the\s+)?(?P<also>{_FILE}){_KIND})\s+{_SAYS}",
    # Everything in X returns ...; all code under X checks ...
    rf"^(?:everything|anything|(?:all|every|each|any)(?:\s+[^\s:,()]+){{1,2}}?)\s+{_IN}\s+(?:the\s+)?{_FILES}{_KIND}\s+\w+",
    # In X, ...
    rf"^(?:{_IN}|for)\s+(?:the\s+)?{_FILES}{_KIND}\s*,\s*(?!there\b|you\s+(?:can|will|find)\b|you'll\b)",
    # When you change X; before editing X; whenever you add an endpoint to X
    rf"\b(?:when|whenever|before|after|if|while)\s+(?:you(?:'re)?\s+)?{_EDIT}\s+(?:the\s+|anything\s+in\s+)?{_FILES}",
    rf"\b(?:when|whenever|before|after|if|while)\s+(?:you(?:'re)?\s+)?(?:add|creat|writ|work|{_EDIT})(?:e|ing)?\s+"
    rf"(?:(?!(?:use|using|look|see|with|from|like|run|put|check|it|them|document|list|describe|register|note|record|mention)\b)[^\s:,()]+\s+){{0,3}}(?:in|to|on|under|inside)\s+(?:the\s+)?{_FILES}",
    # Never edit X
    rf"\b(?:never|don't|do not|avoid|not)\s+(?:\w+ly\s+)?{_EDIT}\s+(?:the\s+)?{_FILES}",
)]
_EXAMPLE = re.compile(
    r"\b(?:eg|ie|examples?|for instance|such as|like|see|shows?|shown|demonstrat\w*|illustrat\w*|copy|follow|similar to|reference)\b", re.IGNORECASE
)
_SENTENCE = re.compile(r"(?<=[.;!?])\s+|\s+[–—]\s+|\n{2,}")
_MARKER = re.compile(r"(?m)^\s*(?:[-*+]|\d+[.)])\s+")


def governed(text: str) -> set[int]:
    """The numbers of the files this text is about. In it, each name is written as ``START number END``."""
    text = re.sub(r"\b(e)\.(g)\.|\b(i)\.(e)\.", lambda m: "".join(g for g in m.groups() if g), text)
    text = _MARKER.sub("\n\n", text.replace("**", "").replace("__", ""))
    found: set[int] = set()
    for sentence in _SENTENCE.split(text):
        sentence = " ".join(sentence.split())
        if START not in sentence:
            continue
        if m := _LABEL.match(sentence):
            found |= _numbers(m["files"])
        for clause in re.split(r":\s", sentence):
            if _EXAMPLE.search(clause):
                continue  # the file may well be the example
            for form in _GOVERNS:
                for m in form.finditer(clause):
                    found |= _numbers(" ".join(g for g in m.groupdict().values() if g))
    return found


def _numbers(files: str) -> set[int]:
    return {int(n) for n in re.findall(f"{START}(\\d+){END}", files)}


# A heading is about the file it names if there is little else in it, and not a word about using it.
_HEADING_USES = re.compile(r"\b(?:us(?:e|es|ing)|how|why|from|with|see|examples?|import\w*|call\w*|run\w*)\b", re.IGNORECASE)


def heading_governs(title: str, name: str) -> bool:
    rest = title.replace(name, " ")
    return len(re.findall(r"\w+", rest)) <= 3 and not _HEADING_USES.search(rest)
