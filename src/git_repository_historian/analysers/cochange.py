from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime
from itertools import combinations
from typing import Final, Protocol

from git_repository_historian.analysers.eligibility import eligibility
from git_repository_historian.analysers.evidence import build_evidence, counted_notes
from git_repository_historian.analysers.lineage import follow
from git_repository_historian.analysers.models import (
    Analyser,
    FileLineage,
    Pair,
    Pairs,
    Partner,
    Partners,
    Share,
    Weighted,
)
from git_repository_historian.analysers.settings import AnalyserSettings
from git_repository_historian.analysers.weighting import Weigher
from git_repository_historian.models import ChangeKind
from git_repository_historian.store.aggregates import ReadView
from git_repository_historian.store.models import PathKey, Selection, Visibility

REACHABLE: Final = frozenset({Visibility.REACHABLE})
MINIMUM_SHARED: Final = 3
MAXIMUM_RENAMES: Final = 10_000

Names = tuple[PathKey, ...]


@dataclass(frozen=True, slots=True)
class _Touch:
    names: Names
    identity: PathKey


@dataclass(frozen=True, slots=True)
class _Commit:
    commit: str
    seconds: int
    weight: float
    touches: tuple[_Touch, ...]


@dataclass(slots=True)
class _Count:
    unweighted: int = 0
    weighted: float = 0.0

    def add(self, weight: float) -> None:
        self.unweighted += 1
        self.weighted += weight

    @property
    def value(self) -> Weighted:
        return Weighted(self.weighted, self.unweighted)


class _Renames:
    __slots__ = ("_moves", "_times")

    def __init__(self) -> None:
        self._moves: dict[PathKey, list[tuple[int, PathKey]]] = {}
        self._times: dict[PathKey, list[int]] = {}

    def add(self, seconds: int, old: PathKey, new: PathKey) -> None:
        self._moves.setdefault(old, []).append((seconds, new))

    def settle(self) -> None:
        for path, moves in self._moves.items():
            moves.sort(key=lambda move: move[0])
            self._times[path] = [move[0] for move in moves]

    def resolve(self, path: PathKey, seconds: int) -> PathKey:
        for _ in range(MAXIMUM_RENAMES):
            moves = self._moves.get(path)
            if not moves:
                return path
            index = bisect_right(self._times[path], seconds)
            if index == len(moves):
                return path
            seconds, path = moves[index]
        return path


def _history(view: ReadView, selection: Selection, weigher: Weigher) -> list[_Commit]:
    renames = _Renames()
    raw: list[tuple[str, int, list[Names]]] = []
    for item in view.commit_changes(selection):
        if not item.changes:
            continue
        names: list[Names] = []
        for change in item.changes:
            if (
                change.kind is ChangeKind.RENAMED
                and change.old_path is not None
                and change.new_path is not None
            ):
                renames.add(item.author_seconds, change.old_path, change.new_path)
            found = tuple(path for path in (change.new_path, change.old_path) if path is not None)
            if found:
                names.append(found)
        raw.append((item.commit, item.author_seconds, names))
    renames.settle()
    commits: list[_Commit] = []
    for commit, seconds, names_list in raw:
        touches = tuple(_Touch(names, renames.resolve(names[0], seconds)) for names in names_list)
        commits.append(_Commit(commit, seconds, weigher.of(seconds), touches))
    return commits


def _counts(commits: Iterable[_Commit]) -> dict[PathKey, _Count]:
    counts: dict[PathKey, _Count] = {}
    for commit in commits:
        for identity in {touch.identity for touch in commit.touches}:
            counts.setdefault(identity, _Count()).add(commit.weight)
    return counts


def _share(part: Weighted, whole: Weighted) -> Share:
    return Share(
        part.weighted / whole.weighted if whole.weighted > 0 else 0.0,
        part.unweighted / whole.unweighted if whole.unweighted > 0 else 0.0,
    )


class _Folder:
    __slots__ = ("_prefix",)

    def __init__(self, folder: str) -> None:
        self._prefix = folder.strip("/") + "/"

    def holds(self, path: PathKey, _seconds: int = 0) -> bool:
        return path.text is not None and path.text.startswith(self._prefix)


class _Area(Protocol):
    def holds(self, path: PathKey, author_seconds: int) -> bool: ...


def _order(shared: Weighted, name: PathKey) -> tuple[float, int, str, str]:
    return (-shared.weighted, -shared.unweighted, name.text or "", name.fingerprint or "")


def _base(
    since: datetime | None, until: datetime | None, visibility: frozenset[Visibility]
) -> Selection:
    return Selection(since=since, until=until, visibility=visibility)


def partners(
    view: ReadView,
    settings: AnalyserSettings,
    *,
    path: PathKey | None = None,
    folder: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    visibility: frozenset[Visibility] = REACHABLE,
    minimum_shared: int = MINIMUM_SHARED,
    limit: int | None = None,
) -> Partners:
    if (path is None) == (folder is None):
        raise ValueError("partners need a path or a folder")
    _check(minimum_shared, limit)
    base = _base(since, until, visibility)
    lineage: FileLineage | None = None
    inside: _Area
    if path is not None:
        (lineage,) = follow(view, [path], visibility)
        area = replace(base, paths=lineage.names)
        inside = lineage
    else:
        area = replace(base, folders=frozenset({folder or ""}))
        inside = _Folder(folder or "")
    whole = eligibility(view, Analyser.COCHANGE, settings, base)
    target = eligibility(view, Analyser.COCHANGE, settings, area)
    weigher = Weigher(view.newest_author_seconds(visibility), settings.half_life_days)
    commits = _history(view, whole.selection, weigher)
    counts = _counts(commits)
    target_count = _Count()
    shared: dict[PathKey, _Count] = {}
    linked: list[tuple[_Commit, set[PathKey]]] = []
    for commit in commits:
        hits = [
            any(inside.holds(name, commit.seconds) for name in touch.names)
            for touch in commit.touches
        ]
        if not any(hits):
            continue
        target_count.add(commit.weight)
        others = {
            touch.identity for touch, hit in zip(commit.touches, hits, strict=True) if not hit
        }
        for identity in others:
            shared.setdefault(identity, _Count()).add(commit.weight)
        linked.append((commit, others))
    kept = {identity for identity, count in shared.items() if count.unweighted >= minimum_shared}
    backing: dict[PathKey, list[str]] = {identity: [] for identity in kept}
    for commit, others in linked:
        for identity in others & kept:
            backing[identity].append(commit.commit)
    total = target_count.value
    found = [
        Partner(
            identity,
            shared[identity].value,
            counts[identity].value,
            _share(shared[identity].value, total),
            _share(shared[identity].value, counts[identity].value),
            tuple(backing[identity]),
        )
        for identity in kept
    ]
    found.sort(key=lambda partner: _order(partner.shared, partner.path))
    supporting = dict.fromkeys(commit for partner in found for commit in partner.shared_commits)
    notes = [*counted_notes(target.counted), *(lineage.notes() if lineage else ())]
    return Partners(
        path,
        folder,
        tuple(found if limit is None else found[:limit]),
        len(found),
        total,
        lineage,
        visibility != REACHABLE,
        build_evidence(view.state(), supporting, target.left_out, notes),
    )


def pairs(
    view: ReadView,
    settings: AnalyserSettings,
    folder: str,
    *,
    since: datetime | None = None,
    until: datetime | None = None,
    visibility: frozenset[Visibility] = REACHABLE,
    minimum_shared: int = MINIMUM_SHARED,
    limit: int | None = None,
) -> Pairs:
    _check(minimum_shared, limit)
    base = _base(since, until, visibility)
    area = replace(base, folders=frozenset({folder}))
    whole = eligibility(view, Analyser.COCHANGE, settings, base)
    target = eligibility(view, Analyser.COCHANGE, settings, area)
    weigher = Weigher(view.newest_author_seconds(visibility), settings.half_life_days)
    commits = _history(view, whole.selection, weigher)
    counts = _counts(commits)
    member = _Folder(folder)
    shared: dict[tuple[PathKey, PathKey], _Count] = {}
    linked: list[tuple[_Commit, list[PathKey]]] = []
    for commit in commits:
        within = sorted(
            {
                touch.identity
                for touch in commit.touches
                if any(member.holds(name) for name in touch.names)
            },
            key=lambda name: (name.text or "", name.fingerprint or ""),
        )
        if len(within) < 2:
            continue
        for first, second in combinations(within, 2):
            shared.setdefault((first, second), _Count()).add(commit.weight)
        linked.append((commit, within))
    kept = {key for key, count in shared.items() if count.unweighted >= minimum_shared}
    backing: dict[tuple[PathKey, PathKey], list[str]] = {key: [] for key in kept}
    for commit, within in linked:
        for key in combinations(within, 2):
            if key in backing:
                backing[key].append(commit.commit)
    found = [
        Pair(
            first,
            second,
            shared[(first, second)].value,
            counts[first].value,
            counts[second].value,
            _share(shared[(first, second)].value, counts[first].value),
            _share(shared[(first, second)].value, counts[second].value),
            tuple(backing[(first, second)]),
        )
        for first, second in kept
    ]
    found.sort(
        key=lambda pair: (*_order(pair.shared, pair.first), *_order(pair.shared, pair.second)[2:])
    )
    supporting = dict.fromkeys(commit for pair in found for commit in pair.shared_commits)
    return Pairs(
        folder,
        tuple(found if limit is None else found[:limit]),
        len(found),
        visibility != REACHABLE,
        build_evidence(view.state(), supporting, target.left_out, counted_notes(target.counted)),
    )


def _check(minimum_shared: int, limit: int | None) -> None:
    if minimum_shared < 1:
        raise ValueError("the minimum number of shared commits must be at least 1")
    if limit is not None and limit < 0:
        raise ValueError("the limit cannot be negative")
