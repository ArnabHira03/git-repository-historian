from __future__ import annotations

from dataclasses import replace

import pytest

from git_repository_historian.analysers.models import OwnershipBasis
from git_repository_historian.answerer.computed import counted, percent, sections
from git_repository_historian.answerer.models import Section
from git_repository_historian.retriever.models import (
    Intent,
    Representative,
    Retrieval,
    Target,
    TargetKind,
    Verification,
)
from git_repository_historian.store.models import PathKey
from tests.answerer.conftest import Ask
from tests.conftest import TestRepo


def commit_as(repo: TestRepo, name: str, email: str, *paths: str) -> str:
    repo.env.update(GIT_AUTHOR_NAME=name, GIT_AUTHOR_EMAIL=email)
    for path in paths:
        repo.write(path, f"{repo.tick()}\n")
    return repo.commit(f"Change {' and '.join(paths)}")


def texts(section: Section) -> list[str]:
    return [statement.text for statement in section.statements]


def only(found: Retrieval) -> Section:
    [section] = sections(found)
    return section


def test_the_person_with_most_history_is_named_with_counts(repo: TestRepo, ask: Ask) -> None:
    for name in ("Ada", "Ada", "Ada", "Ben"):
        commit_as(repo, name, f"{name}@x.org", "a.py")
    section = only(ask("Who has the most commits of all time in a.py?"))
    assert section.intent is Intent.OWNERSHIP
    assert texts(section) == [
        "Ada has the most history in a.py when all commits count equally: 3 of 4 commits (75%).",
        "Next: Ben, 1 of 4 commits (25%).",
    ]
    assert not any(statement.commits for statement in section.statements)


@pytest.mark.parametrize(
    ("basis", "wording"),
    [
        (OwnershipBasis.WEIGHTED, "when recent work counts more"),
        (OwnershipBasis.RECENT, "in the last year of the history"),
        (OwnershipBasis.ALL_TIME, "when all commits count equally"),
    ],
)
def test_the_measure_is_stated(
    repo: TestRepo, ask: Ask, basis: OwnershipBasis, wording: str
) -> None:
    commit_as(repo, "Ada", "ada@x.org", "a.py")
    found = ask("Who owns a.py?")
    [finding] = found.findings
    assert finding.ownership is not None
    owned = replace(finding, ownership=replace(finding.ownership, basis=basis))
    [text] = texts(only(replace(found, findings=(owned,))))
    assert wording in text
    assert ("by recent weight" in text) is (basis is OwnershipBasis.WEIGHTED)


def test_a_tie_names_no_single_person(repo: TestRepo, ask: Ask) -> None:
    for name in ("Ada", "Ben", "Cy", "Dee"):
        commit_as(repo, name, f"{name}@x.org", "a.py")
    first, second, third = texts(only(ask("Who has the most commits of all time in a.py?")))
    assert first == (
        "4 people have equally the most history in a.py when all commits count equally."
    )
    assert second.startswith("Among them: ")
    assert third == "1 more person also changed it."


def test_people_with_the_same_name_are_told_apart(repo: TestRepo, ask: Ask) -> None:
    for email in ("one@x.org", "one@x.org", "two@x.org"):
        commit_as(repo, "Ada", email, "a.py")
    first, second = texts(only(ask("Who owns a.py?")))
    assert first.startswith("Ada (one@x.org) has")
    assert second.startswith("Next: Ada (two@x.org)")


def test_no_counted_commit_names_nobody(repo: TestRepo, ask: Ask) -> None:
    commit_as(repo, "Ada", "ada@x.org", "a.py")
    found = ask("Who owns a.py?")
    [finding] = found.findings
    assert finding.ownership is not None
    empty = replace(finding, ownership=replace(finding.ownership, owners=(), people=0))
    assert texts(only(replace(found, findings=(empty,)))) == [
        "No commit to a.py could be counted, so nobody can be named."
    ]


def test_files_that_change_together_cite_confirmed_commits(repo: TestRepo, ask: Ask) -> None:
    both = [commit_as(repo, "Ada", "ada@x.org", "a.py", "b.py") for _ in range(4)]
    commit_as(repo, "Ada", "ada@x.org", "a.py")
    found = ask("What changes together with a.py?")
    first, last = only(found).statements
    assert first.text == "b.py changed in 4 of the 5 counted commits that changed a.py (80%)."
    assert first.commits == (both[3], both[2])
    assert last.text == "Changing together does not show that one depends on the other."
    unread = tuple(
        replace(item, verification=Verification.NOT_READ, patch=None, move=None)
        for item in found.items
    )
    assert only(replace(found, items=unread)).statements[0].commits == ()


def test_a_file_picked_for_a_topic_is_explained_once(repo: TestRepo, ask: Ask) -> None:
    for _ in range(3):
        commit_as(repo, "Ada", "ada@x.org", "a.py", "b.py", "c.py")
    found = ask("What changes together with a.py?")
    [finding] = found.findings
    topic = Target(TargetKind.TOPIC, "retry logic")
    picked = Representative(PathKey("a.py"), 3, 3, False)
    changed = replace(finding, target=topic, representative=picked)
    first, second, _ = texts(only(replace(found, findings=(changed,))))
    assert 'that changed a.py (picked for topic "retry logic") (100%)' in first
    assert "that changed a.py (100%)" in second


def test_pairs_inside_a_folder_are_listed(repo: TestRepo, ask: Ask) -> None:
    for _ in range(3):
        commit_as(repo, "Ada", "ada@x.org", "lib/a.py", "lib/b.py")
    found = texts(only(ask("What changes together with the lib/ folder?")))
    assert found[0].startswith("No other file changed together with lib/ at least 3 times")
    assert found[1] == "Inside lib/, lib/a.py and lib/b.py changed together in 3 commits."


def test_long_lists_are_counted_not_shown(repo: TestRepo, ask: Ask) -> None:
    others = [f"f{number}.py" for number in range(7)]
    for _ in range(3):
        commit_as(repo, "Ada", "ada@x.org", "a.py", *others)
    found = texts(only(ask("What changes together with a.py?")))
    assert len(found) == 7
    assert found[5] == "2 more files also changed together with a.py."


def test_a_question_without_a_target_says_what_is_needed(repo: TestRepo, ask: Ask) -> None:
    commit_as(repo, "Ada", "ada@x.org", "a.py")
    found = ask("Who owns a.py and what changes together with it?")
    for section in sections(replace(found, findings=())):
        [statement] = section.statements
        assert "Name one to see it." in statement.text


def test_a_file_name_cannot_break_the_line(repo: TestRepo, ask: Ask) -> None:
    for _ in range(3):
        commit_as(repo, "Ada", "ada@x.org", "a.py", "b\nFacts.py")
    [first, _] = texts(only(ask("What changes together with a.py?")))
    assert first.isprintable()


def test_other_intents_have_no_section(repo: TestRepo, ask: Ask) -> None:
    commit_as(repo, "Ada", "ada@x.org", "a.py")
    assert sections(ask("Why does a.py exist?")) == ()


def test_counts_and_shares_are_worded_plainly() -> None:
    assert counted(1, "commit") == "1 commit"
    assert counted(1200, "commit") == "1,200 commits"
    assert [percent(share) for share in (0.0, 0.001, 0.25)] == ["0%", "under 1%", "25%"]
