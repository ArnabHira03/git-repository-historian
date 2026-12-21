from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from git_repository_historian.analysers.models import Person
from git_repository_historian.store.models import Identity

_EMPTY: Mapping[int, int] = MappingProxyType({})


@dataclass(frozen=True, slots=True)
class People:
    persons: tuple[Person, ...]
    _by_identity: Mapping[int, Person] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        index = {identity: person for person in self.persons for identity in person.identities}
        object.__setattr__(self, "_by_identity", MappingProxyType(index))

    def of(self, identity: int) -> Person:
        return self._by_identity[identity]


def _group_key(identity: Identity) -> str:
    if identity.email:
        return identity.email.casefold()
    return f"#{identity.key}"


def _person(key: str, members: list[Identity], last_seen: Mapping[int, int]) -> Person:
    newest = sorted(
        members,
        key=lambda member: (member.key in last_seen, last_seen.get(member.key, 0), member.key),
        reverse=True,
    )
    name = next((member.name for member in newest if member.name is not None), None)
    email = next((member.email for member in newest if member.email), None)
    return Person(key, name, email, tuple(sorted(member.key for member in members)))


def group_people(identities: Iterable[Identity], last_seen: Mapping[int, int] = _EMPTY) -> People:
    groups: dict[str, list[Identity]] = {}
    for identity in identities:
        groups.setdefault(_group_key(identity), []).append(identity)
    return People(tuple(_person(key, groups[key], last_seen) for key in sorted(groups)))
