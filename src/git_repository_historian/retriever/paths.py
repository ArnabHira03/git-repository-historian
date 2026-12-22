from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from typing import Final

from git_repository_historian.models import ChangeKind
from git_repository_historian.store.aggregates import ReadView
from git_repository_historian.store.models import LineageRow, PathKey, Selection, Visibility

_REACHABLE: Final = frozenset({Visibility.REACHABLE})


class FileNames:
    __slots__ = ("_rows", "_view")

    def __init__(self, view: ReadView) -> None:
        self._view = view
        self._rows: dict[PathKey, list[LineageRow]] = {}

    def read(self, keys: Iterable[PathKey]) -> None:
        wanted = [key for key in dict.fromkeys(keys) if key not in self._rows]
        if not wanted:
            return
        for key in wanted:
            self._rows[key] = []
        fresh = frozenset(wanted)
        for row in self._view.path_lineage(wanted, _REACHABLE):
            for side in {row.old_path, row.new_path}:
                if side is not None and side in fresh:
                    self._rows[side].append(row)

    def onward(self, key: PathKey) -> tuple[PathKey, ...]:
        names = [key]
        while True:
            self.read((names[-1],))
            rows = self._rows[names[-1]]
            if (
                not rows
                or rows[-1].kind is not ChangeKind.RENAMED
                or rows[-1].old_path != names[-1]
            ):
                return tuple(names)
            following = rows[-1].new_path
            if following is None or following in names:
                return tuple(names)
            names.append(following)

    def current(self, key: PathKey) -> PathKey:
        return self.onward(key)[-1]

    def deleted(self, key: PathKey) -> bool:
        self.read((key,))
        rows = self._rows[key]
        return bool(rows) and rows[-1].kind is ChangeKind.DELETED

    def last_commit(self, key: PathKey) -> str | None:
        self.read((key,))
        rows = self._rows[key]
        return rows[-1].commit if rows else None


def touching_commits(
    view: ReadView, files: Iterable[tuple[PathKey, Iterable[PathKey]]]
) -> dict[PathKey, set[str]]:
    commits: dict[PathKey, set[str]] = {}
    owners: dict[PathKey, set[PathKey]] = defaultdict(set)
    for file, names in files:
        commits.setdefault(file, set())
        for name in names:
            owners[name].add(file)
    if not owners:
        return commits
    for row in view.commit_changes(Selection(paths=frozenset(owners))):
        for change in row.changes:
            for side in {change.old_path, change.new_path}:
                if side is not None:
                    for file in owners.get(side, ()):
                        commits[file].add(row.commit)
    return commits


def stem(text: str) -> str:
    folder, slash, name = text.rpartition("/")
    return folder + slash + (name[: name.rindex(".")] if "." in name[1:] else name)
