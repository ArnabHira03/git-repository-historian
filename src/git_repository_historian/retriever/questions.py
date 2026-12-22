from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Final

from git_repository_historian.retriever.errors import QuestionError
from git_repository_historian.retriever.models import Intent, Interpreter, QuestionPlan, Supplied

MAXIMUM_QUESTION: Final = 2000
MAXIMUM_ENTRIES: Final = 30
MAXIMUM_ENTRY: Final = 500

_MONTHS: Final = (
    "jan",
    "feb",
    "mar",
    "apr",
    "may",
    "jun",
    "jul",
    "aug",
    "sep",
    "oct",
    "nov",
    "dec",
)
_MONTH: Final = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"
)
_YEAR: Final = r"(?:19|20)\d\d"
_DATE: Final = (
    rf"(?:{_YEAR}-\d\d-\d\d|{_YEAR}-\d\d|\d\d?\s+{_MONTH}\s+{_YEAR}"
    rf"|{_MONTH}\s+\d\d?,?\s+{_YEAR}|{_MONTH}\s+{_YEAR}|{_YEAR})"
    r"(?![\w/-]|\.\d|\s+(?:lines|files|commits|bytes|times|characters|ms|seconds)\b)"
)


def _compiled(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


_RANGE: Final = _compiled(
    rf"\b(?:between\s+(?P<a>{_DATE})\s+and|from\s+(?P<b>{_DATE})\s+(?:to|until|till|through))"
    rf"\s+(?P<last>{_DATE})"
)
_SINCE: Final = _compiled(rf"\b(?:since|from|starting(?:\s+(?:in|from))?)\s+(?P<date>{_DATE})")
_AFTER: Final = _compiled(rf"\bafter\s+(?P<date>{_DATE})")
_BEFORE: Final = _compiled(rf"\bbefore\s+(?P<date>{_DATE})")
_UNTIL: Final = _compiled(rf"\b(?:until|till|up\s+to|through)\s+(?P<date>{_DATE})")
_DURING: Final = _compiled(rf"\b(?:in|during|on)\s+(?:(?:early|mid|late)[\s-]+)?(?P<date>{_DATE})")

_QUOTED: Final = re.compile(
    r"(?P<tick>`+)(?P<code>[^`\n]+)(?P=tick)"
    r'|"(?P<double>[^"\n]+)"'
    r"|(?<!\w)'(?P<single>[^'\n]+)'(?!\w)"
)
_ADDRESS: Final = _compiled(r"\b[a-z][a-z0-9+.-]*://\S+")
_TOKEN: Final = re.compile(r"[^\s,;]+")
_COMMIT: Final = re.compile(r"[0-9a-fA-F]{7,64}")
_COMMIT_WORD: Final = _compiled(r"\b(?:commit|revision|sha)\s+[(\[]?$")
_IDENTIFIER: Final = re.compile(
    r"@?(?P<name>[^\W\d]\w*(?:(?:\.|::|#|->)[^\W\d]\w*)*)(?P<call>\([^()]*\)?)?"
)
_JOINS: Final = re.compile(r"\.|::|#|->")
_CAMEL: Final = re.compile(r"[a-z0-9][A-Z]|[A-Z]{2}[a-z]{2}")
_LINES: Final = re.compile(r"(?::\d+(?:[-:]\d+)?|#L\d+(?:-L?\d+)?)$")
_PATH_PART: Final = re.compile(r"[\w.+@$~()\[\]-]+")
_SPACED_PART: Final = re.compile(r"[\w.+@$~()\[\] -]+")
_WORD: Final = re.compile(r"[^\W_]+(?:['-][^\W_]+)*")
_STRAIGHT: Final = str.maketrans({0x2018: "'", 0x2019: "'", 0x201C: '"', 0x201D: '"'})
_CONTROL: Final = re.compile(r"[\x00-\x1f\x7f]")

_EXTENSIONS_TEXT: Final = """
adoc bash bat c cc cfg cjs conf cpp cs css csv cxx dart ex exs fs go gradle graphql groovy h hpp
hs html ini ipynb java jl js json jsx kt kts less lock lua m md mjs ml mm php pl plist po
properties proto ps1 py pyi pyx r rb rs rst sass scala scss sh sql svelte svg swift tex tf toml
ts tsx txt vb vue xml yaml yml zig zsh
"""
_EXTENSIONS: Final = frozenset(_EXTENSIONS_TEXT.split())
_FILE_NAMES_TEXT: Final = """
AUTHORS CHANGELOG CODEOWNERS CONTRIBUTING Dockerfile Gemfile HISTORY Jenkinsfile LICENSE
Makefile NOTICE Pipfile Procfile README Rakefile
"""
_FILE_NAMES: Final = frozenset(_FILE_NAMES_TEXT.split())
_NOT_PATHS_TEXT: Final = """
and/or client/server either/or i/o input/output n/a on/off read/write request/response tcp/ip
true/false yes/no
"""
_NOT_PATHS: Final = frozenset(_NOT_PATHS_TEXT.split())
_PRODUCTS_TEXT: Final = """
asp.net github gitlab graphql ios javascript macos mysql next.js node.js nosql oauth postgresql
pypi sqlite typescript vue.js
"""
_PRODUCTS: Final = frozenset(_PRODUCTS_TEXT.split())
_COMMON_TEXT: Final = """
a about actually after all along also always an and another any anyone anything are around as at
away back be because been before behind being between both but by came can can't class classes
code codebase come commit commits contain contains could day days developer developers did
didn't directory do does doesn't doing don't done each else ever every exist existed existing
exists explain file files find first folder folders for from function functions get gets git
give go goes got had handle handled handles handling happen happened happens has have having
here him history how i i'd i'm if in into is isn't it it's its itself just last latest led like
list look made mainly make many may me method methods might module modules month months more
most mostly much my need needed needs no nobody not now of often on one ones only or other our
out over package packages part parts people person place please present project purpose reason
reasons recent recently repo repository same see shall she should show since so some somebody
someone something still such support supported supports tell than that that's the their them
then there there's these they thing things this those through time times to today together too
under until up us use used uses using usually very want was wasn't way we week weeks were
weren't what what's when where whether which while who who's whole whom whose why will with
within without work works would written wrote year years yet you your
"""
_COMMON: Final = frozenset(_COMMON_TEXT.split())

_CHANGED: Final = (
    r"(?:chang(?:e|ed|ing)|add(?:ed)?|introduced?|removed?|deleted?|renamed?|replaced?|dropp?(?:ed)?"
    r"|moved?|modif(?:y|ied)|updated?|rewritten|refactor(?:ed)?|reverted?|fix(?:ed)?|touch(?:ed)?)"
)
_NOT_END: Final = r"[^?!\n]"
_WORDING: Final = tuple(
    (intent, _compiled(pattern))
    for intent, pattern in (
        (
            Intent.CHANGES_TOGETHER,
            rf"\b(what\b{_NOT_END}{{0,60}}?\bchang(?:es?|ed|ing))\s+(?:when|whenever|if)\b"
            rf"{_NOT_END}{{0,200}}?\b(chang(?:es|ed|ing))\b",
        ),
        (
            Intent.CHANGES_TOGETHER,
            r"\b(?:co-?)?chang(?:es?|ed|ing)\s+(?:(?:often|usually|always|most)\s+)?"
            r"(?:together|along(?:side)?|with)\b",
        ),
        (Intent.CHANGES_TOGETHER, r"\b(?:related\s+files|(?:de)?coupled|coupling|co-?changes?)\b"),
        (Intent.CHANGES_TOGETHER, r"\b(?:go(?:es)?|modified|updated|edited)\s+together\b"),
        (Intent.OWNERSHIP, r"\b(?:who|owns?|owned|owners?|ownership|knows|most\s+history)\b"),
        (Intent.OWNERSHIP, r"\bmaintain(?:s|ed|ers?)\b"),
        (
            Intent.EVOLUTION,
            rf"\b(how\s+(?:has|have|did))\b{_NOT_END}{{0,200}}?"
            r"\b(chang(?:e|ed)|develop(?:ed)?|gr[eo]wn?|progress(?:ed)?)\b",
        ),
        (
            Intent.EVOLUTION,
            r"\b(?:architecture|evol(?:ve[sd]?|ving|ution)|over\s+(?:time|the\s+years)"
            r"|current\s+(?:shape|structure)|history\s+of)\b",
        ),
        (
            Intent.WHY_EXISTS,
            rf"\b(why\s+(?:was|were|did))\b{_NOT_END}{{0,200}}?"
            r"\b(?:(add(?:ed)?|created?|written|built)|(?=introduced?))\b",
        ),
        (
            Intent.WHEN_CHANGED,
            r"\b(?:when\s+(?:did|was|were|has|have)|changed|introduced|removed)\b",
        ),
        (
            Intent.WHEN_CHANGED,
            rf"\b(why\s+(?:was|were|did|has|have))\b{_NOT_END}{{0,200}}?\b({_CHANGED})\b",
        ),
        (Intent.WHEN_CHANGED, r"\b(?:what|which)\s+(?:commits?\s+)?(?:recent(?:ly)?\s+)?changes\b"),
        (
            Intent.WHY_EXISTS,
            r"\b(?:why\s+(?:is|are|do|does|has|have)(?:n't)?|purpose\s+of|reasons?\s+(?:for|behind))\b",
        ),
    )
)
_ACTIONS: Final = _compiled(
    r"\b(?:change|changed|added|introduced?|removed|deleted|renamed|replaced|dropped|moved|modified"
    r"|updated|rewritten|refactored|reverted|fixed|touched)\b"
)


@dataclass(slots=True)
class _Found:
    paths: list[str] = field(default_factory=list)
    names: list[str] = field(default_factory=list)
    phrases: list[str] = field(default_factory=list)
    commits: list[str] = field(default_factory=list)


def prepare(
    question: str,
    *,
    interpreter: Interpreter | None = None,
    path: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
) -> QuestionPlan:
    _check_question(question)
    chosen = interpret if interpreter is None else interpreter
    plan = check_plan(replace(_as_plan(chosen(question)), supplied=frozenset()))
    supplied: set[Supplied] = set()
    if path is not None:
        cleaned = clean_path(path)
        if cleaned in ("", "."):
            raise QuestionError("name a file or folder inside the repository")
        plan = replace(plan, paths=(cleaned,))
        supplied.add(Supplied.PATH)
    if since is not None or until is not None:
        plan = replace(plan, since=since, until=until)
        supplied |= {Supplied.SINCE} if since is not None else set()
        supplied |= {Supplied.UNTIL} if until is not None else set()
    return check_plan(replace(plan, supplied=frozenset(supplied)))


def interpret(question: str) -> QuestionPlan:
    _check_question(question)
    found = _Found()
    text = _take_quoted(question.translate(_STRAIGHT), found)
    text = _ADDRESS.sub(_blank, text)
    since, until, text = _take_dates(text)
    text = _take_tokens(text, found)
    intents, text = _take_intents(text)
    return QuestionPlan(
        intents=intents or (Intent.WHY_EXISTS,),
        assumed=not intents,
        paths=_unique(found.paths),
        names=_unique(found.names),
        phrases=_unique(found.phrases),
        commits=_unique(found.commits),
        words=_words(text)[:MAXIMUM_ENTRIES],
        since=since,
        until=until,
    )


def check_plan(plan: QuestionPlan) -> QuestionPlan:
    _as_plan(plan)
    if not isinstance(plan.intents, tuple) or not plan.intents:
        raise QuestionError("a question plan needs at least one intent")
    if not all(isinstance(intent, Intent) for intent in plan.intents):
        raise QuestionError("the question plan has an unknown intent")
    if type(plan.assumed) is not bool:
        raise QuestionError("the question plan must say whether the intent was assumed")
    if not isinstance(plan.supplied, frozenset) or not all(
        isinstance(item, Supplied) for item in plan.supplied
    ):
        raise QuestionError("the question plan has an unknown supplied value")
    for name in ("paths", "names", "phrases", "commits", "words"):
        _check_entries(getattr(plan, name), name)
    for path in plan.paths:
        if path.startswith("/") or any(part in ("", ".", "..") for part in path.split("/")):
            raise QuestionError(
                "a path must be inside the repository, without empty, . or .. parts"
            )
    if not all(_COMMIT.fullmatch(commit) and commit == commit.lower() for commit in plan.commits):
        raise QuestionError("a commit ID needs 7 to 64 lowercase hexadecimal digits")
    for when in (plan.since, plan.until):
        if when is not None and (not isinstance(when, datetime) or when.utcoffset() is None):
            raise QuestionError("dates need a time zone")
    if plan.since is not None and plan.until is not None and plan.since > plan.until:
        raise QuestionError("the start date is after the end date")
    return replace(
        plan,
        intents=tuple(dict.fromkeys(plan.intents)),
        paths=_unique(plan.paths),
        names=_unique(plan.names),
        phrases=_unique(plan.phrases),
        commits=_unique(plan.commits),
        words=_unique(plan.words),
    )


def clean_path(text: str) -> str:
    cleaned = text.strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.strip("/")


def _as_plan(plan: object) -> QuestionPlan:
    if not isinstance(plan, QuestionPlan):
        raise QuestionError("the question could not be turned into a plan")
    return plan


def _check_question(question: object) -> None:
    if not isinstance(question, str) or not any(map(str.isalnum, question)):
        raise QuestionError("the question needs at least one letter or digit")
    if len(question) > MAXIMUM_QUESTION:
        raise QuestionError(f"the question must be at most {MAXIMUM_QUESTION} characters")


def _check_entries(entries: object, name: str) -> None:
    if not isinstance(entries, tuple) or len(entries) > MAXIMUM_ENTRIES:
        raise QuestionError(f"the question plan can have at most {MAXIMUM_ENTRIES} {name}")
    for entry in entries:
        if (
            not isinstance(entry, str)
            or len(entry) > MAXIMUM_ENTRY
            or not any(map(str.isalnum, entry))
            or _CONTROL.search(entry)
        ):
            raise QuestionError(
                f"{name} in a question plan must be text of at most {MAXIMUM_ENTRY} characters, "
                "with a letter or digit and no control characters"
            )


def _unique(entries: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(entries))


def _blank(match: re.Match[str]) -> str:
    return " " * len(match[0])


def _erase(text: str, start: int, end: int) -> str:
    return text[:start] + " " * (end - start) + text[end:]


def _take_quoted(text: str, found: _Found) -> str:
    for match in _QUOTED.finditer(text):
        content = next(value for key, value in match.groupdict().items() if key != "tick" and value)
        content = " ".join(content.split())
        if not any(map(str.isalnum, content)):
            continue
        if _COMMIT.fullmatch(content) and _mixed(content):
            found.commits.append(content.lower())
        elif (path := _path(content, quoted=True)) is not None:
            found.paths.append(path)
        elif (name := _name(content, certain=match["code"] is not None)) is not None:
            found.names.append(name)
        else:
            found.phrases.append(content)
    return _QUOTED.sub(_blank, text)


def _take_tokens(text: str, found: _Found) -> str:
    for match in _TOKEN.finditer(text):
        token = _trimmed(match[0])
        if _COMMIT.fullmatch(token) and (
            _mixed(token) or _COMMIT_WORD.search(text[: match.start()])
        ):
            found.commits.append(token.lower())
        elif (name := _name(token, certain=False, call_only=True)) is not None:
            found.names.append(name)
        elif (path := _path(token, quoted=False)) is not None:
            found.paths.append(path)
        elif (name := _name(token, certain=False)) is not None:
            found.names.append(name)
        else:
            continue
        text = _erase(text, *match.span())
    return text


def _trimmed(token: str) -> str:
    token = token.lstrip("([{<\"'*").rstrip(".:!?\"'*>]}")
    token = re.sub(r"'s$", "", token)
    while token.endswith(")") and token.count(")") > token.count("("):
        token = token[:-1].rstrip(".:!?")
    return token


def _mixed(text: str) -> bool:
    return any(map(str.isdigit, text)) and any(map(str.isalpha, text))


def _path(text: str, *, quoted: bool) -> str | None:
    folder = text.endswith("/")
    cleaned = clean_path(_LINES.sub("", text))
    if not cleaned or cleaned.lower() in _NOT_PATHS | _PRODUCTS:
        return None
    parts = cleaned.split("/")
    last = parts[-1]
    stem, _, extension = last.rpartition(".")
    is_file = (
        last in _FILE_NAMES
        or (bool(stem) and extension.lower() in _EXTENSIONS)
        or re.fullmatch(r"\.[a-z][\w.-]+", last) is not None
    )
    shape = _SPACED_PART if quoted and is_file else _PATH_PART
    if not all(shape.fullmatch(part) for part in parts):
        return None
    if is_file or (folder and any(map(str.isalnum, cleaned))):
        return cleaned
    if len(parts) == 1 or not any(map(str.isalpha, last)):
        return None
    return cleaned


def _name(text: str, *, certain: bool, call_only: bool = False) -> str | None:
    match = _IDENTIFIER.fullmatch(text)
    if match is None:
        return None
    name = match["name"]
    if not any(map(str.isalnum, name)):
        return None
    if certain or match["call"] is not None:
        return name
    if call_only or name.lower() in _PRODUCTS:
        return None
    parts = _JOINS.split(name)
    joined = len(parts) > 1 and all(len(part) > 1 for part in parts)
    return name if joined or "_" in name or _CAMEL.search(name) else None


def _take_dates(text: str) -> tuple[datetime | None, datetime | None, str]:
    since: datetime | None = None
    until: datetime | None = None
    for pattern in (_RANGE, _SINCE, _AFTER, _BEFORE, _UNTIL, _DURING):
        match = pattern.search(text)
        if match is None:
            continue
        if pattern is _RANGE:
            start, end = _period(match["a"] or match["b"])[0], _period(match["last"])[1]
        else:
            start, end = _period(match["date"])
        if since is None and pattern in (_RANGE, _SINCE, _DURING):
            since = start
        if since is None and pattern is _AFTER:
            since = end + timedelta(seconds=1)
        if until is None and pattern in (_RANGE, _UNTIL, _DURING):
            until = end
        if until is None and pattern is _BEFORE:
            until = start - timedelta(seconds=1)
        text = _erase(text, *match.span())
    return since, until, text


def _period(text: str) -> tuple[datetime, datetime]:
    numbers = [int(item) for item in re.findall(r"\d+", text)]
    letters = re.search(r"[A-Za-z]{3}", text)
    if letters is None:
        year, month, day = (*numbers, None, None)[:3]
    else:
        year, month = numbers[-1], _MONTHS.index(letters[0].lower()) + 1
        day = numbers[0] if len(numbers) > 1 else None
    try:
        start = datetime(year or 1, month or 1, day or 1, tzinfo=UTC)
        if day == 0 or month == 0:
            raise ValueError
    except ValueError:
        raise QuestionError("the question has a date that does not exist") from None
    if day is not None:
        following = start + timedelta(days=1)
    elif month is not None:
        following = (start + timedelta(days=31)).replace(day=1)
    else:
        following = start.replace(year=start.year + 1)
    return start, following - timedelta(seconds=1)


def _take_intents(text: str) -> tuple[tuple[Intent, ...], str]:
    found: list[Intent] = []
    for intent, pattern in _WORDING:
        while (match := pattern.search(text)) is not None:
            found.append(intent)
            for start, end in match.regs[1:] or match.regs:
                if start >= 0:
                    text = _erase(text, start, end)
    if Intent.WHEN_CHANGED in found:
        text = _ACTIONS.sub(_blank, text)
    return tuple(dict.fromkeys(found)), text


def _words(text: str) -> tuple[str, ...]:
    found: list[str] = []
    for match in _WORD.finditer(text):
        word = re.sub(r"'s$", "", match[0].lower())
        if len(word) > 1 and any(map(str.isalpha, word)) and word not in _COMMON:
            found.append(word)
    return _unique(found)
