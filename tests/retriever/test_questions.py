from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from typing import Any, cast

import pytest

from git_repository_historian.analysers.models import OwnershipBasis
from git_repository_historian.retriever.errors import QuestionError
from git_repository_historian.retriever.models import Intent, QuestionPlan, Supplied
from git_repository_historian.retriever.questions import (
    MAXIMUM_ENTRIES,
    MAXIMUM_ENTRY,
    MAXIMUM_QUESTION,
    check_plan,
    interpret,
    prepare,
)

WHY = Intent.WHY_EXISTS
WHEN = Intent.WHEN_CHANGED
GROWTH = Intent.EVOLUTION
TOGETHER = Intent.CHANGES_TOGETHER
WHO = Intent.OWNERSHIP
PLAN = QuestionPlan((WHY,), words=("retry",))


def day(year: int, month: int = 1, number: int = 1) -> datetime:
    return datetime(year, month, number, tzinfo=UTC)


def end(year: int, month: int = 1, number: int = 1) -> datetime:
    return day(year, month, number) - timedelta(seconds=1)


@pytest.mark.parametrize(
    ("question", "intents"),
    [
        ("Why is there a retry limit?", (WHY,)),
        ("Why does the pool exist?", (WHY,)),
        ("Why are there two parsers?", (WHY,)),
        ("Why doesn't the pool close?", (WHY,)),
        ("Why doesn\u2019t the pool close?", (WHY,)),
        ("What is the purpose of the pool?", (WHY,)),
        ("Why was the pool added?", (WHY,)),
        ("When did the timeout change?", (WHEN,)),
        ("What changed in the pool?", (WHEN,)),
        ("Why was the pool removed?", (WHEN, WHY)),
        ("Which commit introduced the pool?", (WHEN,)),
        ("Why was the pool introduced?", (WHY, WHEN)),
        ("How did the architecture evolve?", (GROWTH,)),
        ("How has the pool changed over time?", (GROWTH,)),
        ("What led to the current shape of the pool?", (GROWTH,)),
        ("Which files change together?", (TOGETHER,)),
        ("What changes with the pool?", (TOGETHER,)),
        ("What else changes when the pool changes?", (TOGETHER,)),
        ("Which are the related files?", (TOGETHER,)),
        ("What is tightly coupled to the pool?", (TOGETHER,)),
        ("Who knows the pool?", (WHO,)),
        ("Who owns it?", (WHO,)),
        ("Who has the most history here?", (WHO,)),
        ("Who introduced the pool?", (WHO, WHEN)),
        ("Who owns the pool and how did it evolve?", (WHO, GROWTH)),
    ],
)
def test_intent_wording(question: str, intents: tuple[Intent, ...]) -> None:
    plan = interpret(question)
    assert plan.intents == intents
    assert not plan.assumed
    assert set(plan.words) <= {"pool", "timeout", "retry", "limit", "parsers", "close", "two"} | {
        "tightly"
    }


@pytest.mark.parametrize(
    ("question", "intents"),
    [
        ("Which other modules have to be updated if the parser moves?", (TOGETHER,)),
        ("whenever we modify the scheduler, does anything else break", (TOGETHER,)),
        ("Files that are edited in tandem with cache.py", (TOGETHER,)),
        ("Is the lexer updated alongside the parser?", (TOGETHER,)),
        ("What other tests should I run through after touching the scanner", (TOGETHER,)),
        ("the scheduler and what tends to be in the same commits", (TOGETHER,)),
        ("Who are the main contributors to the scheduler?", (WHO,)),
        ("which developer would you go to for the parser", (WHO,)),
        ("point of contact for the scanner?", (WHO,)),
        ("Give me the history of the scheduler", (GROWTH,)),
        ("walk me through the scheduler", (GROWTH,)),
        ("how did the scheduler end up like this", (GROWTH,)),
        ("What were the major changes to the scheduler?", (GROWTH,)),
        ("Which release dropped the scheduler?", (WHEN,)),
        ("how long ago was the scheduler deleted", (WHEN,)),
        ("Was the scheduler ever reverted?", (WHEN,)),
        ("what's the scheduler for", (WHY,)),
        ("How come the scheduler retries?", (WHY,)),
        ("What is the motivation for the scheduler", (WHY,)),
        ("What does the scheduler do?", (WHY,)),
        ("Reasoning behind the scheduler", (WHY,)),
    ],
)
def test_other_ways_to_ask(question: str, intents: tuple[Intent, ...]) -> None:
    plan = interpret(question)
    assert (set(plan.intents), plan.assumed) == (set(intents), False)


@pytest.mark.parametrize(
    "question",
    [
        "Why does the pool own its sockets?",
        "Why does the cache keep a list of its own?",
        "Why is there a limit for users who retry?",
    ],
)
def test_own_and_relative_who_are_not_ownership(question: str) -> None:
    assert interpret(question).intents == (WHY,)


@pytest.mark.parametrize(
    ("question", "basis"),
    [
        ("Who knows pool.py best?", OwnershipBasis.WEIGHTED),
        ("Who should review pool.py?", OwnershipBasis.WEIGHTED),
        ("Who maintains pool.py?", OwnershipBasis.WEIGHTED),
        ("Who wrote most of pool.py?", OwnershipBasis.ALL_TIME),
        ("Who has made the most commits to pool.py in total?", OwnershipBasis.ALL_TIME),
        ("Who contributed most to pool.py lately?", OwnershipBasis.RECENT),
        ("who works on pool.py these days", OwnershipBasis.RECENT),
        ("Why was pool.py written?", OwnershipBasis.WEIGHTED),
    ],
)
def test_ownership_wording_chooses_the_ranking(question: str, basis: OwnershipBasis) -> None:
    assert interpret(question).basis is basis


@pytest.mark.parametrize(
    ("question", "whole"),
    [
        ("Who contributed most overall?", True),
        ("Who contributed the most?", True),
        ("Who contributed the most in 2019?", True),
        ("Who are the main contributors?", True),
        ("Who made the largest contribution?", True),
        ("Who has the most commits?", True),
        ("Who contributed most to it?", False),
        ("Who contributed most to the scheduler?", False),
        ("Who contributed most to pool.py?", False),
        ("Who contributed abc1234?", False),
        ("What are the biggest changes to this codebase?", True),
        ("Who owns it?", False),
        ("Who owns the scheduler in this project?", False),
        ("Who owns pool.py in this repo?", False),
    ],
)
def test_the_whole_repository_must_be_named(question: str, whole: bool) -> None:
    assert interpret(question).whole is whole


@pytest.mark.parametrize(
    "question", ["Who contributed the most?", "Who contributed most to it?", "Who contributes?"]
)
def test_contribution_wording_is_not_a_topic(question: str) -> None:
    plan = interpret(question)
    assert (plan.intents, plan.words) == ((WHO,), ())


def test_contribution_wording_keeps_the_topic() -> None:
    assert interpret("Who contributed most to the scheduler?").words == ("scheduler",)


@pytest.mark.parametrize(
    ("question", "introduction"),
    [
        ("When was the pool introduced?", True),
        ("When was send() first added?", True),
        ("the pool, when was that added", True),
        ("When did the pool arrive?", True),
        ("How long ago was pool.py created?", True),
        ("Which commit introduced the pool?", True),
        ("What introduced the pool?", True),
        ("Who introduced the pool?", True),
        ("When was the pool removed?", False),
        ("When did the timeout change?", False),
        ("When was the pool re-introduced?", False),
        ("What changed when the pool was added?", False),
        ("Who created the pool?", False),
        ("Why does the pool exist?", False),
    ],
)
def test_asking_when_something_was_introduced(question: str, introduction: bool) -> None:
    assert interpret(question).introduction is introduction


def test_vague_words_are_used_only_when_nothing_else_is_named() -> None:
    assert interpret("Why was the new version scheduler added?").words == ("version", "scheduler")
    assert interpret("Why is there a relationship?").words == ("relationship",)


def test_no_intent_is_assumed_to_be_why_it_exists() -> None:
    plan = interpret("connection pool")
    assert (plan.intents, plan.assumed) == ((WHY,), True)
    assert plan.words == ("connection", "pool")


@pytest.mark.parametrize(
    ("text", "field", "expected"),
    [
        ("src/requests/adapters.py", "paths", "src/requests/adapters.py"),
        ("./src/requests/", "paths", "src/requests"),
        ("src/requests", "paths", "src/requests"),
        ("adapters.py", "paths", "adapters.py"),
        ("adapters.py:120-130", "paths", "adapters.py"),
        ("adapters.py's", "paths", "adapters.py"),
        ("(adapters.py)", "paths", "adapters.py"),
        (".gitignore", "paths", ".gitignore"),
        ("Makefile", "paths", "Makefile"),
        ('"docs/my notes.md"', "paths", "docs/my notes.md"),
        ("HTTPAdapter", "names", "HTTPAdapter"),
        ("maxRetries", "names", "maxRetries"),
        ("max_retries", "names", "max_retries"),
        ("__init__", "names", "__init__"),
        ("send()", "names", "send"),
        ("Session.send(url)", "names", "Session.send"),
        ("requests.adapters", "names", "requests.adapters"),
        ("Gson::fromJson", "names", "Gson::fromJson"),
        ("@pytest.fixture", "names", "pytest.fixture"),
        ("`send`", "names", "send"),
        ('"connection pool"', "phrases", "connection pool"),
        ("'connection pool'", "phrases", "connection pool"),
        ("\u201cconnection pool\u201d", "phrases", "connection pool"),
        ('"timeout"', "phrases", "timeout"),
        ("ABC1234", "commits", "abc1234"),
        ("commit 1234567", "commits", "1234567"),
        ("`" + "a1" * 20 + "`", "commits", "a1" * 20),
        ("retry-after", "words", "retry-after"),
        ("TLS", "words", "tls"),
    ],
)
def test_recognised_items(text: str, field: str, expected: str) -> None:
    plan = interpret(f"Why is {text} here?")
    for name in ("paths", "names", "phrases", "commits", "words"):
        assert getattr(plan, name) == ((expected,) if name == field else ()), name


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("read/write", ("read", "write")),
        ("HTTP/2", ("http",)),
        ("version 2.32.0", ("version",)),
        ("20240101", ()),
        ("defaced", ("defaced",)),
        ("GitHub", ("github",)),
        ("URLs", ("urls",)),
        ("https://example.com/a/b.py", ()),
        ("e.g. pools", ("pools",)),
    ],
)
def test_look_alikes_stay_words(text: str, words: tuple[str, ...]) -> None:
    assert interpret(f"Why is {text} here?") == QuestionPlan((WHY,), words=words)


@pytest.mark.parametrize(
    ("text", "since", "until"),
    [
        ("since 2019", day(2019), None),
        ("since March 2019", day(2019, 3), None),
        ("since 2019-03-04", day(2019, 3, 4), None),
        ("after 2019", day(2020), None),
        ("after 4 March 2019", day(2019, 3, 5), None),
        ("before 2019", None, end(2019)),
        ("before 2019-03", None, end(2019, 3)),
        ("until 2019", None, end(2020)),
        ("in 2019", day(2019), end(2020)),
        ("in late 2019", day(2019), end(2020)),
        ("on March 4, 2019", day(2019, 3, 4), end(2019, 3, 5)),
        ("during December 2019", day(2019, 12), end(2020)),
        ("between 2018 and 2019", day(2018), end(2020)),
        ("from May 2018 to 2019-02", day(2018, 5), end(2019, 3)),
        ("after 2015 and before 2018", day(2016), end(2018)),
        ("in 2000 lines", None, None),
        ("in 2.0", None, None),
    ],
)
def test_simple_dates(text: str, since: datetime | None, until: datetime | None) -> None:
    plan = interpret(f"What changed in the pool {text}?")
    assert (plan.since, plan.until) == (since, until)
    assert plan.intents == (WHEN,)
    if since or until:
        assert plan.words == ("pool",)


@pytest.mark.parametrize("text", ["2019-02-30", "2019-13", "2019-00", "31 June 2019"])
def test_impossible_dates_refused(text: str) -> None:
    with pytest.raises(QuestionError, match="does not exist"):
        interpret(f"What changed since {text}?")


def test_repeats_are_listed_once_in_question_order() -> None:
    plan = interpret("Why do b.py and a.py need b.py and the pool, pool, cache?")
    assert plan.paths == ("b.py", "a.py")
    assert plan.words == ("pool", "cache")


def test_many_topic_words_are_cut() -> None:
    words = [f"topic{letter}{other}" for letter in "abcdefgh" for other in "abcdefgh"]
    assert interpret(" ".join(words)).words == tuple(words[:MAXIMUM_ENTRIES])


def test_caller_values_override_the_question() -> None:
    question = "What changed in a.py for HTTPAdapter between 2018 and 2019?"
    plain = prepare(question)
    assert plain == interpret(question)
    given = prepare(question, path="./src/b.py", since=day(2020))
    assert given.paths == ("src/b.py",)
    assert given.names == ("HTTPAdapter",)
    assert (given.since, given.until) == (day(2020), None)
    assert given.supplied == {Supplied.PATH, Supplied.SINCE}
    assert prepare(question, until=day(2020)).supplied == {Supplied.UNTIL}


@pytest.mark.parametrize("path", ["", ".", "./", "/", "../a.py", "a//b.py", "a\0b"])
def test_bad_caller_paths_refused(path: str) -> None:
    with pytest.raises(QuestionError):
        prepare("why is it here", path=path)


@pytest.mark.parametrize("question", ["", "  ", "?!", "a" * (MAXIMUM_QUESTION + 1), None])
def test_bad_questions_refused_before_the_interpreter_runs(question: Any) -> None:
    def never(question: str, /) -> QuestionPlan:
        raise AssertionError

    with pytest.raises(QuestionError):
        prepare(question, interpreter=never)
    with pytest.raises(QuestionError):
        interpret(question)


def test_other_interpreters_pass_the_same_checks() -> None:
    def claims(question: str, /) -> QuestionPlan:
        return replace(PLAN, supplied=frozenset({Supplied.PATH}))

    def climbs(question: str, /) -> QuestionPlan:
        return replace(PLAN, paths=("../secret",))

    assert prepare("retry", interpreter=claims) == PLAN
    with pytest.raises(QuestionError, match="inside the repository"):
        prepare("retry", interpreter=climbs)
    with pytest.raises(QuestionError, match="could not be turned"):
        prepare("retry", interpreter=cast(Any, lambda question: {"intents": ["sql"]}))


@pytest.mark.parametrize(
    "values",
    [
        {"intents": ()},
        {"intents": ("why_exists",)},
        {"intents": [WHY]},
        {"assumed": 1},
        {"basis": "weighted"},
        {"whole": 1},
        {"introduction": 1},
        {"supplied": frozenset({"path"})},
        {"paths": ("/etc/passwd",)},
        {"paths": ("a/../b",)},
        {"paths": "a.py"},
        {"names": ("a\nb",)},
        {"names": (3,)},
        {"phrases": ("--",)},
        {"phrases": ("x" * (MAXIMUM_ENTRY + 1),)},
        {"words": tuple(f"w{number}" for number in range(MAXIMUM_ENTRIES + 1))},
        {"commits": ("abc123",)},
        {"commits": ("ABC1234",)},
        {"commits": ("abc123g",)},
        {"since": datetime(2020, 1, 1)},
        {"until": "2020"},
        {"since": day(2021), "until": day(2020)},
    ],
)
def test_bad_plans_refused(values: dict[str, Any]) -> None:
    with pytest.raises(QuestionError):
        check_plan(replace(PLAN, **values))


def test_checked_plan_drops_repeats_and_keeps_zones() -> None:
    zone = timezone(timedelta(hours=5))
    plan = replace(
        PLAN,
        intents=(WHEN, WHY, WHEN),
        names=("a", "b", "a"),
        since=datetime(2020, 1, 1, tzinfo=zone),
    )
    checked = check_plan(plan)
    assert checked.intents == (WHEN, WHY)
    assert checked.names == ("a", "b")
    assert checked.since == plan.since


@pytest.mark.parametrize("piece", ["why was ", "what ", "(", "a.", "in 2019 ", "`", "'a ", "a/"])
def test_repeated_text_is_read_quickly(piece: str) -> None:
    question = (piece * MAXIMUM_QUESTION)[: MAXIMUM_QUESTION - 1] + "a"
    started = datetime.now(UTC)
    interpret(question)
    assert datetime.now(UTC) - started < timedelta(seconds=2)
