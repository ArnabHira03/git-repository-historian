from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Final, Protocol

from git_repository_historian.analysers.models import FileLineage, Recreated, Segment
from git_repository_historian.models import ChangeKind, RenameDetection
from git_repository_historian.store.models import LineageRow, PathKey, Visibility

REACHABLE: Final = frozenset({Visibility.REACHABLE})
MAXIMUM_STEPS: Final = 10_000


class LineageSource(Protocol):
    def paths(self) -> tuple[PathKey, ...]: ...

    def path_lineage(
        self, paths: Iterable[PathKey], visibility: frozenset[Visibility] = ...
    ) -> Iterator[LineageRow]: ...


@dataclass(frozen=True, slots=True)
class _Step:
    path: PathKey
    until_seconds: int | None
    until_commit: str | None


class _Rows:
    __slots__ = ("_found", "_source", "_visibility")

    def __init__(self, source: LineageSource, visibility: frozenset[Visibility]) -> None:
        self._source = source
        self._visibility = visibility
        self._found: dict[PathKey, list[LineageRow]] = {}

    def fetch(self, paths: Iterable[PathKey]) -> None:
        wanted = [path for path in dict.fromkeys(paths) if path not in self._found]
        if not wanted:
            return
        fresh = set(wanted)
        for path in wanted:
            self._found[path] = []
        for row in self._source.path_lineage(wanted, self._visibility):
            for side in dict.fromkeys((row.old_path, row.new_path)):
                if side is not None and side in fresh:
                    self._found[side].append(row)

    def of(self, path: PathKey) -> list[LineageRow]:
        self.fetch((path,))
        return self._found[path]


def _renamed_in(row: LineageRow, path: PathKey) -> bool:
    return row.kind is ChangeKind.RENAMED and row.new_path == path and row.old_path != path


def _created(row: LineageRow, path: PathKey) -> bool:
    return row.kind is ChangeKind.ADDED and row.new_path == path


def _deleted(row: LineageRow, path: PathKey) -> bool:
    return row.kind is ChangeKind.DELETED and row.old_path == path


def _left(row: LineageRow, path: PathKey) -> bool:
    return _deleted(row, path) or (
        row.kind is ChangeKind.RENAMED and row.old_path == path and row.new_path != path
    )


def _follow(path: PathKey, rows: _Rows, known: frozenset[PathKey]) -> FileLineage:
    own = rows.of(path)
    gone = bool(own) and _left(own[-1], path)
    segments: list[Segment] = []
    recreated: list[Recreated] = []
    limited: str | None = None
    step: _Step | None = _Step(path, None, None)
    for _ in range(MAXIMUM_STEPS):
        if step is None:
            break
        older = [
            row
            for row in rows.of(step.path)
            if step.until_seconds is None or row.author_seconds < step.until_seconds
        ]
        since: LineageRow | None = None
        following: _Step | None = None
        index = len(older) - 1
        while index >= 0:
            row = older[index]
            if _renamed_in(row, step.path) and row.old_path is not None:
                since = row
                following = _Step(row.old_path, row.author_seconds, row.commit)
                break
            if _created(row, step.path):
                before = older[index - 1] if index > 0 else None
                if before is not None and _deleted(before, step.path):
                    recreated.append(Recreated(step.path, before.commit, row.commit))
                    index -= 2
                    continue
                since = row
                if row.rename_detection is not RenameDetection.FULL:
                    limited = row.commit
                break
            index -= 1
        segments.append(
            Segment(
                step.path,
                None if since is None else since.author_seconds,
                step.until_seconds,
                None if since is None else since.commit,
                step.until_commit,
            )
        )
        step = following
    return FileLineage(
        path,
        path in known,
        tuple(segments),
        tuple(recreated),
        gone,
        limited,
    )


def follow(
    source: LineageSource,
    paths: Iterable[PathKey],
    visibility: frozenset[Visibility] = REACHABLE,
) -> tuple[FileLineage, ...]:
    asked = tuple(dict.fromkeys(paths))
    rows = _Rows(source, visibility)
    rows.fetch(asked)
    known = frozenset(source.paths())
    return tuple(_follow(path, rows, known) for path in asked)
