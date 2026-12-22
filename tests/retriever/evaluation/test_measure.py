from __future__ import annotations

import re
from dataclasses import replace

import pytest

from git_repository_historian.retriever.models import Intent
from git_repository_historian.retriever.settings import RetrieverSettings
from tests.retriever.evaluation.criteria import judge
from tests.retriever.evaluation.measure import (
    LED,
    REPOSITORIES,
    TOP,
    Observed,
    ask,
    check_labels,
    score,
    summarise,
    summarise_groups,
    supplied_plan,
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
    facts: tuple[tuple[str, ...], ...] = (),
) -> Question:
    chosen = asked or (Asked.WHY_EXISTS,)
    return Question("q", "?", chosen, targets, commits, False, "r", leaders, None, facts)


def _observed(
    *,
    outcome: str = "retrieved",
    intents: tuple[str, ...] = ("why_exists",),
    places: tuple[str, ...] = ("src/app.py",),
    leading: tuple[str, ...] = (),
    before: tuple[str, ...] = (),
    after: tuple[str, ...] = (),
    leads: tuple[str, ...] = (),
    verified: tuple[str, ...] = (),
) -> Observed:
    stop = "requirements_met"
    return Observed(
        outcome, intents, places, leading, before, after, leads, stop, 20, 1.0, verified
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
    question = _question(commits=("a", "b"), facts=(("a",), ("b",)))
    low = (*FILLER, "a", "b")
    assert score(question, _observed(after=low)).failure == "ranking"
    assert score(question, _observed(after=(*FILLER, "a"))).failure == "retrieval"
    assert score(question, _observed(after=low, intents=("evolution",))).failure == "interpretation"
    assert score(question, _observed(after=low, places=("b.py",))).failure == "interpretation"
    assert score(question, _observed(outcome="not_found")).failure == "interpretation"


def test_one_commit_of_each_fact_is_enough() -> None:
    question = _question(commits=("a", "b", "c"), facts=(("a", "b"), ("c",)))
    found = score(
        question, _observed(before=("c", *FILLER, "a"), after=("b", "c"), verified=("c",))
    )
    assert found.failure is None
    assert found.facts_before == (TOP + 2, 1)
    assert found.facts_after == (1, 2)
    assert found.stopped_early
    total = summarise([found])
    assert (total["facts_before"], total["facts_after"], total["facts_read"]) == (1, 2, 1)
    assert (total["sufficient"], total["stopped_early"]) == (1, 1)


def test_reading_every_known_fact_is_not_stopping_early() -> None:
    question = _question(commits=("a", "b"), facts=(("a",), ("b",)))
    found = score(question, _observed(before=("a",), after=("a",), verified=("a",)))
    assert found.stopped_early is False
    assert found.failure == "retrieval"


def test_ownership_and_co_change_are_summarised_apart() -> None:
    asked = (Asked.OWNERSHIP, Asked.CHANGES_TOGETHER, Asked.WHY_EXISTS)
    found = [score(_question(intent), _observed()) for intent in asked]
    groups = summarise_groups(found)
    assert {name: group["questions"] for name, group in groups.items()} == {
        "all": 3,
        "ownership": 1,
        "changes_together": 1,
        "why_when_how": 1,
    }


def test_a_supplied_plan_takes_the_intents_and_targets_from_the_label() -> None:
    question = _question(Asked.EVOLUTION, targets=("docs/", "a.py"), commits=("a",))
    plan = supplied_plan(replace(question, text="Who owns `other.py`?"))
    assert plan.intents == (Intent.EVOLUTION,)
    assert plan.paths == ("docs", "a.py")
    whole = supplied_plan(replace(_question(Asked.OWNERSHIP, targets=()), text="Who?"))
    assert (whole.paths, whole.words) == ((), ())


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
    asked = replace(question, text="Why does app.py exist?", facts=((head,),))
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


def test_criteria_count_an_unlocated_target_as_missed() -> None:
    found = score(_question(facts=(("a",),)), _observed(places=(), after=("a",)))
    judged = {item.name: item for item in judge(summarise_groups([found]), supplied=False)}
    assert not judged["target found"].passed
    assert judged["facts in the top 20"].passed
    assert judged["stopped early"].passed
