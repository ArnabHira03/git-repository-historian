from __future__ import annotations

import re
from typing import Final

from git_repository_historian.answerer.sentences import is_merge
from git_repository_historian.retriever.requirements import reasons_in

CAUSE_WORDS: Final = (
    "because",
    "so that",
    "in order to",
    "due to",
    "owing to",
    "thanks to",
    "as a result of",
    "in response to",
    "caused by",
    "therefore",
    "the reason",
    "intended to",
    "meant to",
    "designed to",
    "aimed at",
    "aiming to",
    "for the purpose of",
    "to allow",
    "to avoid",
    "to enable",
    "to ensure",
    "to fix",
    "to help",
    "to improve",
    "to make",
    "to prevent",
    "to provide",
    "to reduce",
    "to simplify",
    "to solve",
)
REASON_WORDS: Final = (
    *CAUSE_WORDS,
    "so as to",
    "the motivation",
    "the rationale",
    "the purpose",
    "the goal",
    "this allows",
    "this avoids",
    "this ensures",
    "this lets",
    "this prevents",
)

_REVERT: Final = re.compile(r"(?:revert|reapply)\s+[\"\u201c]", re.IGNORECASE)
_NAMES_AN_ABILITY: Final = re.compile(
    r"\b(?:how|able|unable|ability|options?|flags?|settings?|commands?|methods?|functions?|helpers?|"
    r"scripts?|tools?|tests?|ways?|support|attempts?|tr(?:y|ies|ied|ying)|fail(?:s|ed|ing|ure)?)"
    r"\s+to\s+\w+",
    re.IGNORECASE,
)
_NOT_A_RESULT: Final = r"(?!(?:and|but|far|few|forth|little|long|many|much|on|or)\b)"
_SO: Final = re.compile(
    rf"(?:^|[,;:(\u2014-]\s*)so\s+{_NOT_A_RESULT}\w"
    r"|(?<![\w.])(?<!\bis\s)(?<!\bare\s)(?<!\bwas\s)(?<!\bwere\s)(?<!\bnot\s)(?<!\bor\s)"
    rf"so\s+{_NOT_A_RESULT}"
    r"(?:(?:an?|all|any|each|every|he|i|it|no|our|she|the|their|there|these|they|this|those|users"
    r"|we|you|your)\b"
    r"|(?:[\w'-]+\s+){1,4}(?:always|are|can|cannot|can't|could|do|does|doesn't|don't|has|have|is"
    r"|must|never|no\s+longer|only|should|still|will|won't|would)\b)",
    re.IGNORECASE,
)


def states_reason(text: str) -> bool:
    if is_merge(text) or _REVERT.match(text):
        return False
    stated = _NAMES_AN_ABILITY.sub(" ", text)
    return bool(reasons_in(stated, REASON_WORDS)) or _SO.search(stated) is not None
