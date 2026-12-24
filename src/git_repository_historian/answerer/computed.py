from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import Final

from git_repository_historian.analysers.cochange import MINIMUM_SHARED
from git_repository_historian.analysers.models import (
    Owner,
    Ownership,
    OwnershipBasis,
    Pairs,
    Partners,
)
from git_repository_historian.answerer.models import Claim, Section
from git_repository_historian.answerer.prompt import one_line
from git_repository_historian.retriever.models import (
    Findings,
    Intent,
    Retrieval,
    Verification,
)
from git_repository_historian.wording import path_text, person_text, target_text

LISTED_OWNERS: Final = 3
LISTED_FILES: Final = 5
SHOWN_COMMITS: Final = 2

MEASURES: Final[Mapping[OwnershipBasis, str]] = {
    OwnershipBasis.WEIGHTED: "when recent work counts more",
    OwnershipBasis.RECENT: "in the last year of the history",
    OwnershipBasis.ALL_TIME: "when all commits count equally",
}


def sections(retrieval: Retrieval) -> tuple[Section, ...]:
    return tuple(
        Section(intent, _statements(retrieval, intent))
        for intent in retrieval.plan.intents
        if intent in (Intent.OWNERSHIP, Intent.CHANGES_TOGETHER)
    )


def _statements(retrieval: Retrieval, intent: Intent) -> tuple[Claim, ...]:
    if intent is Intent.OWNERSHIP:
        found = tuple(_owned(retrieval.findings))
        missing = "who has the most history"
    else:
        found = tuple(_together(retrieval))
        missing = "what changes together"
    if not found:
        text = f"No file or folder was found to work out {missing}. Name one to see it."
        return (Claim(text, ()),)
    return tuple(dict.fromkeys(Claim(one_line(claim.text), claim.commits) for claim in found))


def _place(finding: Findings) -> str:
    if finding.target is None:
        return "the whole repository"
    target = target_text(finding.target)
    if finding.representative is None:
        return target
    return f"{path_text(finding.representative.path)} (picked for {target})"


def _owned(findings: Iterable[Findings]) -> Iterator[Claim]:
    for finding in findings:
        if finding.ownership is not None:
            for text in _owners(finding.ownership, _place(finding)):
                yield Claim(text, ())


def _owners(ownership: Ownership, place: str) -> Iterator[str]:
    owners, basis = ownership.owners, ownership.basis
    measure = MEASURES[basis]
    if not owners:
        when = f" {measure}" if basis is OwnershipBasis.RECENT else ""
        yield f"No commit to {place} could be counted{when}, so nobody can be named."
        return
    names = _names(owners)
    numbers = [
        f"{names[owner.person.key]}, {_numbers(owner, ownership)}"
        for owner in owners[:LISTED_OWNERS]
    ]
    level = sum(_level(owner, owners[0], basis) for owner in owners)
    if level > 1:
        yield f"{level} people have equally the most history in {place} {measure}."
        opening = "They are" if level <= LISTED_OWNERS else "Among them"
        yield f"{opening}: {'; '.join(numbers[:level])}."
        following = numbers[level:]
    else:
        name, held = names[owners[0].person.key], _numbers(owners[0], ownership)
        yield f"{name} has the most history in {place} {measure}: {held}."
        following = numbers[1:]
    if following:
        yield f"Next: {'; '.join(following)}."
    others = ownership.people - len(numbers)
    if others:
        yield f"{counted(others, 'more person', 'more people')} also changed it."


def _level(owner: Owner, first: Owner, basis: OwnershipBasis) -> bool:
    if basis is OwnershipBasis.WEIGHTED:
        return math.isclose(owner.commits.weighted, first.commits.weighted)
    return owner.commits.unweighted == first.commits.unweighted


def _names(owners: Sequence[Owner]) -> dict[str, str]:
    names = {owner.person.key: person_text(owner.person) for owner in owners}
    used = Counter(names.values())
    return {
        owner.person.key: (
            f"{names[owner.person.key]} ({owner.person.email or owner.person.key})"
            if used[names[owner.person.key]] > 1
            else names[owner.person.key]
        )
        for owner in owners
    }


def _numbers(owner: Owner, ownership: Ownership) -> str:
    text = (
        f"{owner.commits.unweighted:,} of {counted(ownership.commits.unweighted, 'commit')} "
        f"({percent(owner.commit_share.unweighted)})"
    )
    if ownership.basis is OwnershipBasis.WEIGHTED:
        text += f", or {percent(owner.commit_share.weighted)} by recent weight"
    return text


def _together(retrieval: Retrieval) -> Iterator[Claim]:
    verified = {
        item.stored.commit.sha
        for item in retrieval.items
        if item.verification is Verification.VERIFIED
    }
    for finding in retrieval.findings:
        place = _place(finding)
        if finding.partners is not None:
            yield from _partners(finding.partners, place, verified)
        if finding.pairs is not None:
            yield from _pairs(finding.pairs, place, verified)
    if any(
        (item.partners and item.partners.partners) or (item.pairs and item.pairs.pairs)
        for item in retrieval.findings
    ):
        yield Claim("Changing together does not show that one depends on the other.", ())


def _partners(partners: Partners, place: str, verified: set[str]) -> Iterator[Claim]:
    total = counted(partners.target_commits.unweighted, "counted commit")
    listed = partners.partners[:LISTED_FILES]
    if not listed:
        yield Claim(
            (
                f"No other file changed together with {place} at least {MINIMUM_SHARED} times "
                f"in {total}."
            ),
            (),
        )
        return
    name = place if partners.path is None else path_text(partners.path)
    for number, item in enumerate(listed):
        share = percent(item.partner_given_target.unweighted)
        yield Claim(
            f"{path_text(item.path)} changed in {item.shared.unweighted:,} of the {total} "
            f"that changed {name if number else place} ({share}).",
            _shown(item.shared_commits, verified),
        )
    others = partners.found - len(listed)
    if others:
        text = counted(others, "more file", "more files")
        yield Claim(f"{text} also changed together with {name}.", ())


def _pairs(pairs: Pairs, place: str, verified: set[str]) -> Iterator[Claim]:
    listed = pairs.pairs[:LISTED_FILES]
    for item in listed:
        yield Claim(
            f"Inside {place}, {path_text(item.first)} and {path_text(item.second)} "
            f"changed together in {counted(item.shared.unweighted, 'commit')}.",
            _shown(item.shared_commits, verified),
        )
    others = pairs.found - len(listed)
    if others:
        text = counted(others, "more pair", "more pairs")
        yield Claim(f"{text} of files inside {place} also changed together.", ())


def _shown(commits: Sequence[str], verified: set[str]) -> tuple[str, ...]:
    return tuple(commit for commit in reversed(commits) if commit in verified)[:SHOWN_COMMITS]


def counted(number: int, one: str, many: str | None = None) -> str:
    return f"{number:,} {one if number == 1 else many or one + 's'}"


def percent(share: float) -> str:
    return "under 1%" if 0 < share < 0.005 else f"{share:.0%}"
