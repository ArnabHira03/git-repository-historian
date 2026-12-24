from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Final

from git_repository_historian.analysers.models import OwnershipBasis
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
a about actually after again against ago all almost along already also although always am among an
and another any anybody anyone anything anyway are aren't around as ask asking at away back bad be
because been before behind being best better between both but by came can can't cannot change
changed changes changing class classes code codebase come comes commit commits contain contains
could couldn't day days developer developers did didn't directory do does doesn't doing don't done
during each either else enough especially etc even ever every everyone everything exactly exist
existed existing exists explain far few file files find first folder folders for from function
functions further gave get gets getting git give given gives go goes going gone good got gotten
had hadn't happen happened happening happens hardly has hasn't have haven't having he help hence
her here him his history how however i i'd i'll i'm i've idea if in instead into is isn't it it'd
it'll it's its itself just keep keeps kept kind know known knows last lately latest least led less
let let's lets life like likely long longer look looking looks lot lots made mainly make makes
making many may maybe me mean meant method methods might mine module modules month months more
most mostly much must my myself near nearly need needed needs never next no nobody none nor
normally not nothing now nowadays of off often oh ok okay on once one ones only onto or other
others ought our ours out over own package packages part particular parts past people perhaps
person place places please point possible possibly present presumably pretty previous probably
project purpose put question quite rather real really reason reasons recent recently regarding
repo repository right said same saw say says see seem seems seen several shall she should
shouldn't show since so some somebody someone something sometimes somewhere soon sort still such
sure take taken takes tell tend tends than thank thanks that that's the their them themselves then
there there's these they they're thing things think thinking this those though through thus time
times to today together too took toward towards tried try trying typically under unless until up
upon us use used uses using usual usually various very via want wanted wants was wasn't way ways
we we'd we'll we're we've week weeks well went were weren't what what's whatever when whenever
where wherever whether which whichever while who who's whoever whole whom whose why will wish with
within without won't wonder wondering work worked working works would wouldn't year years yes yet
you you're your
"""
_COMMON: Final = frozenset(_COMMON_TEXT.split())
_WEAK_TEXT: Final = """
actual add added adding adds alter altered apart appear appeared appears architecture area arrive
arrived authored became become becomes becoming began begin beginning big bigger biggest bit
branch broad brought build building built call called case cause close closely closest commonly
companion companions complete completely contribute contributed contributes contributing
contribution contributions contributor contributors create created current currently decide
decided decision design designed develop developed development different drive drop drove earlier
earliest early edit edited editing edits end ended entire entirely evolution evolve evolved fact
feature features final finally fold general generally go-to grew grow grown growth hand handle
handled handles handling hear important improve improved improvement include included initial
initially involved journey land landed large largest late later lead leading lifetime lived main
maintain maintained maintainer maintainers major manage milestones minor modified modify move
moved moves name named new newer notable old older origin original originally overall period point
problem problems progress progressed purpose rationale reasoning refactoring related relationship
restructured restructuring rewrite role serve serves shape ship shipped ships significant sit sits
small solve solved solves source start started starting state step stop stopped stops story
structural structure stuff support supported supports suppose supposed sweeping thought throughout
timeline total touch touched touches touching turn turned update updated updates updating walk
whenever wide worth writes writing written wrote
"""
_WEAK: Final = frozenset(_WEAK_TEXT.split())

_CHANGED: Final = (
    r"(?:chang(?:e|ed|ing)|add(?:ed)?|introduced?|removed?|deleted?|renamed?|replaced?|dropp?(?:ed)?"
    r"|moved?|modif(?:y|ied)|updated?|rewritten|refactor(?:ed)?|reverted?|fix(?:ed)?|touch(?:ed)?"
    r"|switch(?:ed)?|split|merged?|deprecated?|taken\s+out|got\s+rid\s+of|get\s+rid\s+of)"
)
_NOT_END: Final = r"[^?!\n]"
_TOUCH: Final = (
    r"(?:co-?)?(?:chang(?:e|es|ed|ing)|edit(?:s|ed|ing)?|touch(?:es|ed|ing)?|modif(?:y|ies|ied|ying)"
    r"|updat(?:e|es|ed|ing)|mov(?:e|es|ed|ing)|commit(?:s|ted|ting)?|alter(?:s|ed|ing)?"
    r"|tweak(?:s|ed|ing)?|adjust(?:s|ed|ing)?)"
)
_OFTEN: Final = (
    r"(?:(?:often|usually|always|most|mostly|typically|frequently|commonly|regularly"
    r"|generally)\s+)?"
)
_BESIDE: Final = (
    r"(?:together|along(?:side)?|in\s+(?:tandem|lockstep|step|sync|parallel|concert|unison)"
    r"|hand\s+in\s+hand|side\s+by\s+side|at\s+the\s+same\s+time|in\s+one\s+go)"
)
_LEAD_ROLE: Final = r"(?:main|original|primary|top|biggest|lead|principal|key|core|most\s+active)"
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
            rf"\b({_TOUCH})\b(?:\s+[\w/.-]+){{0,2}}?\s+({_BESIDE})(?:\s+with)?\b",
        ),
        (
            Intent.CHANGES_TOGETHER,
            rf"\b(?:co-?)?(?:chang(?:es?|ed|ing)|committed|modified|updated|edited|touched)\s+"
            rf"{_OFTEN}(?:with|along)\b",
        ),
        (
            Intent.CHANGES_TOGETHER,
            rf"\b(?:what|which|anything)\b{_NOT_END}{{0,60}}?\b(?:else|other\s+[\w-]+)\b"
            rf"(?!\s+(?:changed|happened)\b){_NOT_END}{{0,100}}?\b(?:needs?|have\s+to|has\s+to"
            rf"|should|must|tends?|break|affect(?:s|ed)?|follow|{_TOUCH})\b",
        ),
        (
            Intent.CHANGES_TOGETHER,
            r"\b(?:if|when(?:ever)?|every\s+time|each\s+time|any\s*time)\s+"
            r"(?:i|we|you|one|people|someone|somebody|anyone|devs|developers)\s+(?:\w+ly\s+)?"
            r"(?:change|edit|touch|modify|update|move|alter|tweak|adjust|work\s+on)\b",
        ),
        (
            Intent.CHANGES_TOGETHER,
            r"\b(?:related\s+files|(?:de)?coupled|coupling|co-?chang(?:e|es|ed|ing)|companions?"
            r"|counterparts?|hand\s+in\s+hand|in\s+(?:tandem|lockstep)|knock-?on|ripple"
            r"|same\s+commits?|same\s+change)\b",
        ),
        (
            Intent.CHANGES_TOGETHER,
            r"\b(?:go(?:es)?|modified|updated|edited|belongs?|travels?|comes?|paired|ships?)\s+"
            r"(?:together|along(?:side)?)\b",
        ),
        (
            Intent.CHANGES_TOGETHER,
            rf"\balso\s+(?:\w+ly\s+)?(?:needs?|have|has|gets?|got|be|been)\b{_NOT_END}{{0,40}}?"
            rf"\b{_TOUCH}\b",
        ),
        (
            Intent.OWNERSHIP,
            r"(?<!\busers\s)(?<!\bpeople\s)(?<!\bthose\s)(?<!\banyone\s)(?<!\bsomeone\s)"
            r"(?<!\bdevelopers\s)(?<!\bcallers\s)(?<!\bclients\s)"
            r"\b(?:who(?:'s|m|se)?|owns|owned|owners?|ownership|knows|most\s+history)\b",
        ),
        (Intent.OWNERSHIP, r"\bmaintain(?:s|ed|ers?)\b"),
        (
            Intent.OWNERSHIP,
            rf"\b(?:{_LEAD_ROLE}\s+(?:authors?|contributors?|developers?|committers?|person)"
            r"|(?:which|what)\s+(?:person|people|developers?|contributors?|engineers?|authors?)"
            r"|contributors|experts?|go-to\s+(?:person|developer)|point\s+of\s+contact)\b",
        ),
        (
            Intent.EVOLUTION,
            rf"\b(how\s+(?:has|have|had|did))\b{_NOT_END}{{0,200}}?"
            r"\b(chang(?:e|ed)|develop(?:ed)?|gr[eo]wn?|progress(?:ed)?|improved?|matured?"
            r"|evolved?|shift(?:ed)?|moved?|restructured|reworked|been\s+handled"
            r"|end(?:ed)?\s+up|bec[oa]me|come\s+(?:to|about)|get\s+(?:to|here))\b",
        ),
        (Intent.EVOLUTION, r"\bhow\s+(?:has|have|had)\b"),
        (
            Intent.EVOLUTION,
            r"\b(?:architecture|evol(?:ve[sd]?|ving|ution)|current\s+(?:shape|structure|form|design)"
            r"|(?:over|through(?:out)?|across|down)\s+(?:time|(?:the\s+)?(?:years|releases|versions))"
            r"|history\s+(?:of|behind)|'s\s+history|(?:whole|full|entire|brief|short)\s+history"
            r"|stor(?:y|ies)|timeline|journey|milestones?|walk\s+(?:me|us)\s+through|trace"
            r"|from\s+(?:the\s+)?(?:start|beginning|day\s+one)|since\s+the\s+(?:start|beginning)"
            r"|(?:big|bigger|biggest|major|main|significant|notable|important|large|structural"
            r"|sweeping|key)\s+(?:\w+\s+)?(?:changes|shifts|steps|rewrites|refactorings))\b",
        ),
        (
            Intent.WHY_EXISTS,
            rf"\b(why\s+(?:was|were|did))\b{_NOT_END}{{0,200}}?"
            r"\b(?:(add(?:ed)?|created?|written|built)|(?=introduced?))\b",
        ),
        (
            Intent.WHEN_CHANGED,
            rf"(?=\bwhy\s+(?:was|were|did|has|have)\b){_NOT_END}{{0,200}}?\b({_CHANGED})\b",
        ),
        (
            Intent.WHEN_CHANGED,
            r"\b(?:when\s+(?:did|was|were|has|have|had|exactly)|since\s+when|how\s+long\s+ago"
            r"|at\s+(?:what|which)\s+point|(?:what|which)\s+(?:release|version|year|month|date"
            r"|commits?|pr|pull\s+request)|changed|(?:re-?)?introduced|removed|reverted|undone"
            r"|rolled\s+back|backed\s+out)\b",
        ),
        (Intent.WHEN_CHANGED, r"\b(?:what|which)\s+(?:recent(?:ly)?\s+)?changes\b"),
        (Intent.WHEN_CHANGED, rf"\b(did)\b{_NOT_END}{{0,200}}?\b(ever)\b"),
        (Intent.WHEN_CHANGED, r"(?:^|[,;.]\s*|\band\s+)when\b"),
        (
            Intent.WHY_EXISTS,
            r"\bwhy(?:'s)?\b(?:\s+(?:is|are|was|were|do|does|did|has|have|had)(?:n't)?\b)?",
        ),
        (
            Intent.WHY_EXISTS,
            r"\b(?:purposes?|rationale|motivat(?:ion|ions|ed)|reasons?|reasoning|justification"
            r"|how\s+come|(?:idea|thinking|point|intent|intention|need|logic)\s+(?:of|behind|for)"
            r"|(?:meant|supposed|intended)\s+to|(?:what|which)\s+(?:problems?|need|bug|issue)"
            r"|what\s+(?:prompted|triggered|caused|drove|motivated))\b",
        ),
        (
            Intent.WHY_EXISTS,
            rf"\b(what(?:'s|\s+(?:is|are|was|were|does|do|did)))\b{_NOT_END}{{0,200}}?"
            r"\b(for(?=\s*(?:[?.!]|$))|doing|do(?=\s*(?:[?.!]|$)))",
        ),
    )
)
_BASES: Final = (
    (
        OwnershipBasis.RECENT,
        _compiled(
            r"\b(?:recent(?:ly)?|lately|currently|current|nowadays|now|these\s+days|of\s+late"
            r"|at\s+the\s+moment|right\s+now|today|(?:this|(?:the\s+)?(?:last|past))\s+"
            r"(?:(?:few|couple\s+of|\d+|twelve|six|three)\s+)?(?:years?|months?|weeks?|quarter))\b"
        ),
    ),
    (
        OwnershipBasis.ALL_TIME,
        _compiled(
            r"\b(?:wr(?:ote|itten)|authored|authors?|creat(?:ed|ors?)|built|made|started|began"
            r"|contributed|contributors?|contributions?|overall|in\s+total|ever|all[\s-]+time"
            r"|historically|over\s+(?:the\s+years|time)|was\s+behind|were\s+behind|originally"
            r"|most\s+(?:commits|history|of\s+the)|did\s+most|has\s+done\s+(?:the\s+)?most)\b"
        ),
    ),
)
_WHOLE: Final = _compiled(
    r"\b(?:overall|project|repo(?:sitory)?|code\s?base|architecture|in\s+general)\b"
)
_ACTIONS: Final = _compiled(
    r"\b(?:change|changed|added|introduced?|removed|deleted|renamed|replaced|dropped|moved|modified"
    r"|updated|rewritten|refactored|reverted|fixed|touched)\b"
)
_INTRODUCED: Final = _compiled(
    r"(?:\b(?:when\s+(?:did|was|were|has|have|had|exactly)|since\s+when|how\s+long\s+ago"
    r"|at\s+(?:what|which)\s+point|(?:what|which)\s+(?:release|version|year|month|date"
    r"|commits?|pr|pull\s+request)|who)\b[^?!,;\n]{0,200}?(?<!re-)|\bwhat\s+(?:first\s+)?)"
    r"\b(?:introduced?|add(?:ed)?|created?|written|built|appear(?:ed)?|arrived?|land(?:ed)?)\b"
)
_CONTRIBUTION_TEXT: Final = """
contribute contributed contributes contributing contribution contributions contributor
contributors big biggest large largest leading main major
"""
_CONTRIBUTION: Final = frozenset(_CONTRIBUTION_TEXT.split())
_CONTRIBUTED: Final = _compiled(r"\b(?:contribut(?:e[sd]?|ing|ions?|ors?)|most\s+commits)\b")
_POINTING: Final = _compiled(r"\b(?:it|its|this|that|these|those|them|here|there)\b")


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
    basis = _basis(text)
    whole = _WHOLE.search(text) is not None
    introduced = _INTRODUCED.search(text) is not None
    contributed = _CONTRIBUTED.search(text) is not None
    pointing = _POINTING.search(text) is not None
    intents, text = _take_intents(text)
    words = _words(text, weak=not whole and not (found.paths or found.names or found.phrases))
    if Intent.OWNERSHIP in intents and contributed and _CONTRIBUTION.issuperset(words):
        words = ()
        whole = whole or not (pointing or found.commits)
    return QuestionPlan(
        intents=intents or (Intent.WHY_EXISTS,),
        assumed=not intents,
        paths=_unique(found.paths),
        names=_unique(found.names),
        phrases=_unique(found.phrases),
        commits=_unique(found.commits),
        words=words[:MAXIMUM_ENTRIES],
        since=since,
        until=until,
        basis=basis if Intent.OWNERSHIP in intents else OwnershipBasis.WEIGHTED,
        whole=whole and not (words or found.paths or found.names or found.phrases),
        introduction=introduced and Intent.WHEN_CHANGED in intents,
    )


def check_plan(plan: QuestionPlan) -> QuestionPlan:
    _as_plan(plan)
    if not isinstance(plan.intents, tuple) or not plan.intents:
        raise QuestionError("a question plan needs at least one intent")
    if not all(isinstance(intent, Intent) for intent in plan.intents):
        raise QuestionError("the question plan has an unknown intent")
    if not isinstance(plan.basis, OwnershipBasis):
        raise QuestionError("the question plan has an unknown ownership ranking")
    if type(plan.whole) is not bool:
        raise QuestionError("the question plan must say whether the whole repository is meant")
    if type(plan.introduction) is not bool:
        raise QuestionError("the question plan must say whether the introduction is asked for")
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


def _basis(text: str) -> OwnershipBasis:
    return next(
        (basis for basis, pattern in _BASES if pattern.search(text)), OwnershipBasis.WEIGHTED
    )


def _words(text: str, *, weak: bool) -> tuple[str, ...]:
    strong: list[str] = []
    others: list[str] = []
    for match in _WORD.finditer(text):
        word = re.sub(r"'s$", "", match[0].lower())
        if len(word) > 1 and any(map(str.isalpha, word)) and word not in _COMMON:
            (others if word in _WEAK else strong).append(word)
    return _unique(strong or (others if weak else ()))
