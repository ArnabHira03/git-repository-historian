from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Final

from git_repository_historian.analysers.eligibility import Eligibility, eligibility
from git_repository_historian.analysers.evidence import build_evidence, counted_notes
from git_repository_historian.analysers.lineage import follow
from git_repository_historian.analysers.models import (
    Analyser,
    Concentration,
    FileLineage,
    Owner,
    Ownership,
    OwnershipBasis,
    Share,
    Weighted,
)
from git_repository_historian.analysers.people import People, group_people
from git_repository_historian.analysers.settings import AnalyserSettings
from git_repository_historian.analysers.weighting import Tally, Weigher
from git_repository_historian.store.aggregates import ReadView
from git_repository_historian.store.models import PathKey, Selection, Visibility

REACHABLE: Final = frozenset({Visibility.REACHABLE})
RECENT_DAYS: Final = 365


@dataclass(frozen=True, slots=True)
class _Touch:
    commit: str
    author: int
    author_seconds: int
    added_lines: int
    deleted_lines: int
    files_without_lines: int


@dataclass(slots=True)
class _Account:
    weigher: Weigher
    commits: Tally = field(init=False)
    added: Tally = field(init=False)
    deleted: Tally = field(init=False)
    lines: Tally = field(init=False)
    last_seconds: int = 0

    def __post_init__(self) -> None:
        self.commits = Tally(self.weigher)
        self.added = Tally(self.weigher)
        self.deleted = Tally(self.weigher)
        self.lines = Tally(self.weigher)

    def add(self, touch: _Touch) -> None:
        seconds = touch.author_seconds
        self.commits.add(seconds)
        self.added.add(seconds, touch.added_lines)
        self.deleted.add(seconds, touch.deleted_lines)
        self.lines.add(seconds, touch.added_lines + touch.deleted_lines)
        self.last_seconds = max(self.last_seconds, seconds)

    def merge(self, other: _Account) -> None:
        self.commits.merge(other.commits)
        self.added.merge(other.added)
        self.deleted.merge(other.deleted)
        self.lines.merge(other.lines)
        self.last_seconds = max(self.last_seconds, other.last_seconds)


def _share(part: Weighted, whole: Weighted) -> Share:
    return Share(
        part.weighted / whole.weighted if whole.weighted > 0 else 0.0,
        part.unweighted / whole.unweighted if whole.unweighted > 0 else 0.0,
    )


def _majority(shares: Iterable[float]) -> int:
    held = 0.0
    for number, share in enumerate(sorted(shares, reverse=True), start=1):
        held += share
        if held > 0.5:
            return number
    return 0


def _file_touches(view: ReadView, selection: Selection, lineage: FileLineage) -> Iterator[_Touch]:
    for item in view.commit_changes(selection):
        held = [
            change
            for change in item.changes
            if any(
                path is not None and lineage.holds(path, item.author_seconds)
                for path in (change.old_path, change.new_path)
            )
        ]
        if not held:
            continue
        yield _Touch(
            item.commit,
            item.author,
            item.author_seconds,
            sum(change.added_lines or 0 for change in held),
            sum(change.deleted_lines or 0 for change in held),
            sum(1 for change in held if change.added_lines is None),
        )


def _folder_touches(view: ReadView, selection: Selection) -> Iterator[_Touch]:
    for item in view.area_commits(selection):
        yield _Touch(
            item.commit,
            item.author,
            item.author_seconds,
            item.added_lines,
            item.deleted_lines,
            item.files_without_lines,
        )


def _owners(
    accounts: dict[int, _Account], people: People, weigher: Weigher, basis: OwnershipBasis
) -> tuple[list[Owner], Weighted, Weighted]:
    merged: dict[str, _Account] = {}
    for identity, account in accounts.items():
        person = people.of(identity)
        merged.setdefault(person.key, _Account(weigher)).merge(account)
    commits = _total(account.commits.value for account in merged.values())
    lines = _total(account.lines.value for account in merged.values())
    by_key = {person.key: person for person in people.persons}
    owners = [
        Owner(
            by_key[key],
            account.commits.value,
            _share(account.commits.value, commits),
            account.added.value,
            account.deleted.value,
            _share(account.lines.value, lines),
            account.last_seconds,
        )
        for key, account in merged.items()
    ]
    weighted = basis is OwnershipBasis.WEIGHTED

    def position(owner: Owner) -> tuple[float, float, str]:
        recent, counted = -owner.commit_share.weighted, -owner.commits.unweighted
        first, second = (recent, counted) if weighted else (counted, recent)
        return first, second, owner.person.key

    owners.sort(key=position)
    return owners, commits, lines


def _total(values: Iterable[Weighted]) -> Weighted:
    weighted = 0.0
    unweighted = 0
    for value in values:
        weighted += value.weighted
        unweighted += value.unweighted
    return Weighted(weighted, unweighted)


def ownership(
    view: ReadView,
    settings: AnalyserSettings,
    *,
    path: PathKey | None = None,
    folder: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    visibility: frozenset[Visibility] = REACHABLE,
    limit: int | None = None,
    basis: OwnershipBasis = OwnershipBasis.WEIGHTED,
    whole: bool = False,
) -> Ownership:
    if [path is not None, folder is not None, whole].count(True) != 1:
        raise ValueError("ownership needs a path, a folder or the whole repository")
    if limit is not None and limit < 0:
        raise ValueError("the limit cannot be negative")
    newest = view.newest_author_seconds(visibility)
    if basis is OwnershipBasis.RECENT and newest is not None:
        window = datetime.fromtimestamp(newest, UTC) - timedelta(days=RECENT_DAYS)
        since = window if since is None else max(since, window)
    lineage: FileLineage | None = None
    base = Selection(since=since, until=until, visibility=visibility)
    if path is not None:
        (lineage,) = follow(view, [path], visibility)
        base = replace(base, paths=lineage.names)
    elif folder is not None:
        base = replace(base, folders=frozenset({folder}))
    allowed: Eligibility = eligibility(view, Analyser.OWNERSHIP, settings, base)
    touches = (
        _file_touches(view, allowed.selection, lineage)
        if lineage is not None
        else _folder_touches(view, allowed.selection)
    )
    weigher = Weigher(newest, settings.half_life_days)
    accounts: dict[int, _Account] = {}
    commits: list[str] = []
    files_without_lines = 0
    for touch in touches:
        accounts.setdefault(touch.author, _Account(weigher)).add(touch)
        commits.append(touch.commit)
        files_without_lines += touch.files_without_lines
    people = group_people(
        (identity for identity in view.people() if identity.key in accounts),
        {identity: account.last_seconds for identity, account in accounts.items()},
    )
    owners, commit_total, line_total = _owners(accounts, people, weigher, basis)
    concentration = None
    if owners:
        concentration = Concentration(
            owners[0].commit_share,
            _majority(owner.commit_share.weighted for owner in owners),
            _majority(owner.commit_share.unweighted for owner in owners),
        )
    notes = [*counted_notes(allowed.counted), *(lineage.notes() if lineage else ())]
    evidence = build_evidence(view.state(), commits, allowed.left_out, notes)
    return Ownership(
        path,
        folder,
        tuple(owners if limit is None else owners[:limit]),
        len(owners),
        commit_total,
        line_total,
        files_without_lines,
        concentration,
        lineage,
        visibility != REACHABLE,
        evidence,
        basis,
    )
