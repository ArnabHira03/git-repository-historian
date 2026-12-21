from __future__ import annotations

import pytest

from git_repository_historian.analysers.models import Person
from git_repository_historian.analysers.people import group_people
from git_repository_historian.store.models import Identity
from tests.analysers.conftest import Store
from tests.conftest import TestRepo


def test_same_email_any_case_is_one_person() -> None:
    people = group_people(
        [Identity(1, "Old", "A@X.com"), Identity(2, "New", "a@x.COM")], {1: 10, 2: 20}
    )
    assert people.persons == (Person("a@x.com", "New", "a@x.COM", (1, 2)),)


def test_missing_last_seen_counts_as_oldest_and_ties_take_highest_key() -> None:
    identities = [Identity(1, "One", "a@x"), Identity(2, "Two", "A@x"), Identity(3, "Three", "a@X")]
    assert group_people(identities, {1: 5}).persons[0].name == "One"
    assert group_people(identities, {1: 5, 2: 5}).persons[0].name == "Two"
    assert group_people(identities).persons[0].name == "Three"


def test_no_email_stays_alone() -> None:
    people = group_people([Identity(3, "X", None), Identity(4, "X", ""), Identity(5, None, None)])
    assert [person.key for person in people.persons] == ["#3", "#4", "#5"]
    assert people.of(4) == Person("#4", "X", None, (4,))


def test_redacted_newest_falls_back_to_newest_known() -> None:
    people = group_people(
        [Identity(1, "Old", "a@x"), Identity(2, "Mid", "A@x"), Identity(3, None, "a@X")],
        {1: 1, 2: 2, 3: 3},
    )
    assert people.of(3) == Person("a@x", "Mid", "a@X", (1, 2, 3))


def test_ordering_and_lookup() -> None:
    people = group_people(
        [Identity(1, "B", "b@x"), Identity(2, "A", "a@x"), Identity(3, "N", None)]
    )
    assert [person.key for person in people.persons] == ["#3", "a@x", "b@x"]
    assert people.of(1).key == "b@x"
    with pytest.raises(KeyError):
        people.of(99)


def _as(repo: TestRepo, name: str, email: str) -> None:
    repo.env |= {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email}


def _persons(store: Store) -> tuple[Person, ...]:
    store.update()
    with store.open() as index, index.read_view() as view:
        last_seen: dict[int, int] = {}
        for change in view.commit_changes():
            last_seen[change.author] = max(
                last_seen.get(change.author, change.author_seconds), change.author_seconds
            )
        authors = [identity for identity in view.people() if identity.key in last_seen]
        return group_people(authors, last_seen).persons


def test_index_people_group_by_email(repo: TestRepo, store: Store) -> None:
    _as(repo, "A One", "A@x.com")
    repo.commit_file("a.txt", "1\n")
    _as(repo, "B Person", "b@x.com")
    repo.commit_file("b.txt", "1\n")
    _as(repo, "A Two", "a@X.com")
    repo.commit_file("a.txt", "2\n")
    persons = _persons(store)
    assert len(persons) == 2
    assert {person.key: person.name for person in persons} == {
        "a@x.com": "A Two",
        "b@x.com": "B Person",
    }


def test_index_people_follow_mailmap(repo: TestRepo, store: Store) -> None:
    _as(repo, "Old Name", "old@x.com")
    repo.commit_file("a.txt", "1\n")
    _as(repo, "New Name", "new@x.com")
    repo.commit_file("a.txt", "2\n")
    repo.commit_file(".mailmap", "New Name <new@x.com> <old@x.com>\n")
    persons = _persons(store)
    assert [(person.key, person.name) for person in persons] == [("new@x.com", "New Name")]
