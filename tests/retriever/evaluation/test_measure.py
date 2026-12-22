from __future__ import annotations

import re
from dataclasses import replace

import pytest

from git_repository_historian.retriever.settings import RetrieverSettings
from tests.retriever.evaluation.measure import (
    LED,
    REPOSITORIES,
    TOP,
    Observed,
    ask,
    check_labels,
    score,
    summarise,
)
from tests.retriever.evaluation.question import Asked, Question
from tests.store.conftest import Store

FULL = re.compile(r"[0-9a-f]{40}")
FILLER = tuple(f"other{number}" for number in range(TOP))


def _question(
    *asked: Asked,
    targets: tuple[str, ...] = ("src/app.py", "docs/"),
    commits: tuple[str, ...] = (),
    leaders: tuple[tuple[str, ...], ...] = (),
) -> Question:
    return Question("q", "?", asked or (Asked.WHY_EXISTS,), targets, commits, False, "r", leaders)


def _observed(
    *,
    outcome: str = "retrieved",
    intents: tuple[str, ...] = ("why_exists",),
    places: tuple[str, ...] = ("src/app.py",),
    leading: tuple[str, ...] = (),
    before: tuple[str, ...] = (),
    after: tuple[str, ...] = (),
    leads: tuple[str, ...] = (),
) -> Observed:
    return Observed(
        outcome, intents, places, leading, before, after, leads, "requirements_met", 20, 1.0
    )


def test_ranks_are_counted_before_and_after_refinement() -> None:
    found = score(
        _question(commits=("a", "b")),
        _observed(before=("a", *FILLER, "b"), after=("b", "a", *FILLER)),
    )
    assert found.before == (1, TOP + 2)
    assert found.after == (2, 1)
    assert found.failure is None
    total = summarise([found])
    assert (total["recall_before"], total["recall_after"]) == (0.5, 1.0)


def test_failures_are_sorted_by_the_first_stage_that_failed() -> None:
    question = _question(commits=("a", "b"))
    low = (*FILLER, "a", "b")
    assert score(question, _observed(after=low)).failure == "ranking"
    assert score(question, _observed(after=(*FILLER, "a"))).failure == "retrieval"
    assert score(question, _observed(after=low, intents=("evolution",))).failure == "interpretation"
    assert score(question, _observed(after=low, places=("b.py",))).failure == "interpretation"
    assert score(question, _observed(outcome="not_found")).failure == "interpretation"


def test_commits_below_the_top_in_leads_and_absent_are_counted_apart() -> None:
    found = score(
        _question(commits=("a", "b", "c", "d")),
        _observed(after=("a", *FILLER, "b"), leads=("c",)),
    )
    total = summarise([found])
    assert total["commits_after"] == 1
    assert total["commits_below"] == 1
    assert total["commits_only_leads"] == 1
    assert total["commits_absent"] == 1


def test_extra_intents_cover_but_are_not_exact() -> None:
    found = score(_question(), _observed(intents=("evolution", "why_exists")))
    assert found.intents_covered
    assert not found.intents_exact


@pytest.mark.parametrize(
    ("places", "first", "anywhere"),
    [
        (("src/app.py",), True, True),
        (("other.py", "docs/guide.md"), False, True),
        (("docs/",), True, True),
        (("docs-old/guide.md",), False, False),
        (("src/",), False, False),
        ((), None, None),
    ],
)
def test_targets_match_a_labelled_file_or_anything_in_a_labelled_folder(
    places: tuple[str, ...], first: bool | None, anywhere: bool | None
) -> None:
    found = score(_question(), _observed(places=places))
    assert (found.target_first, found.target_found) == (first, anywhere)


def test_questions_without_a_target_are_not_judged_on_it() -> None:
    assert score(_question(targets=()), _observed()).target_found is None


def test_leaders_are_judged_by_any_of_their_names() -> None:
    question = _question(Asked.OWNERSHIP, commits=("missing",), leaders=(("Ann", "ann"), ("Bo",)))
    seen = _observed(intents=("ownership",), leading=("ann", "Cy", "Bo"))
    found = score(question, seen)
    assert found.leader_first
    assert (found.leaders, found.leaders_listed) == (2, 2)
    assert found.failure is None
    assert score(question, replace(seen, leading=("Bo", "Ann"))).failure == "ranking"
    assert score(question, replace(seen, leading=("Bo",))).failure == "retrieval"


def test_an_empty_summary_has_no_rates() -> None:
    total = summarise([])
    assert total["questions"] == 0
    assert total["recall_after"] is None
    assert total["seconds_mean"] is None


def test_a_small_repository_is_asked_and_scored(store: Store) -> None:
    head = store.repo.commit_file("app.py", "limit = 1\n", "Add app because limits are needed")
    question = _question(targets=("app.py",), commits=(head,))
    asked = replace(question, text="Why does app.py exist?")
    assert check_labels(store.repo.path, head, [asked]) == []
    missing = replace(question, commits=("0" * 40,))
    assert len(check_labels(store.repo.path, "0" * 40, [missing])) == 2
    (found,) = ask(store.repo.path, [asked], store.options, RetrieverSettings())
    assert found.failure is None
    assert (found.before, found.after, found.target_first) == ((1,), (1,), True)


@pytest.mark.parametrize("name", sorted(REPOSITORIES))
def test_labels_are_well_formed(name: str) -> None:
    labels = REPOSITORIES[name]
    questions: tuple[Question, ...] = labels.QUESTIONS
    assert FULL.fullmatch(labels.PIN)
    assert len(questions) == len({question.key for question in questions}) == 30
    assert sum(question.held_out for question in questions) == 10
    malformed = [
        question.key
        for question in questions
        if not question.asked
        or not all(map(FULL.fullmatch, question.commits))
        or len(question.commits) != len(set(question.commits))
        or bool(question.leaders) is not bool(LED.intersection(question.asked))
        or not all(question.leaders)
    ]
    assert malformed == []
