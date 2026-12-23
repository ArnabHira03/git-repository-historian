from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable, Iterator
from datetime import datetime
from types import MappingProxyType
from typing import Any, Final

from git_repository_historian.models import (
    ChangeKind,
    CommitReferenceKind,
    LineCountGap,
    ObjectType,
    RefKind,
    RenameDetection,
)
from git_repository_historian.redaction.errors import RestoreError
from git_repository_historian.redaction.models import MARKER, RedactedRef
from git_repository_historian.redaction.restore import restore
from git_repository_historian.store.errors import SearchRequestError, ViewClosedError
from git_repository_historian.store.models import (
    AreaCommit,
    ChangeRow,
    CodeSide,
    CommitChanges,
    CommitMatch,
    CommitSize,
    Counted,
    FileMatch,
    Identity,
    LeftOut,
    LineageRow,
    PathKey,
    Ranked,
    Reference,
    Search,
    SearchOrder,
    Selection,
    StoredCommit,
    TagRow,
    ViewState,
    Visibility,
)
from git_repository_historian.store.records import Records, dump, from_blob, member, parse
from git_repository_historian.store.search import check_limit, ranked_expression, to_seconds

BATCH: Final = 2_000
EVERYTHING: Final = Selection()
_OBJECT_ID: Final = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_SHORT_ID: Final = re.compile(r"[0-9a-f]{7,64}")
SEARCH_LIMIT: Final = 200
REACHABLE: Final = frozenset({Visibility.REACHABLE})
_MERGE: Final = "EXISTS (SELECT 1 FROM parents p WHERE p.commit_id = c.id AND p.position = 1)"
_LISTED: Final = "(SELECT value FROM json_each(?))"
_SHAS: Final = "(SELECT unhex(value) FROM json_each(?))"
_TOTAL: Final = "json_extract(c.details, '$.changes_total')"
_CUT: Final = "json_extract(c.details, '$.changes_truncation') IS NOT NULL"
_UNKNOWN: Final = "coalesce(json_extract(c.details, '$.changes_unknown'), 0)"
_DETECTION: Final = "coalesce(json_extract(c.details, '$.rename_detection'), 'full')"
_LINEAGE: Final = (ChangeKind.ADDED.value, ChangeKind.DELETED.value, ChangeKind.RENAMED.value)

_ORDERS: Final = {
    SearchOrder.RELEVANCE: "bm25(code_search), c.author_seconds DESC, f.id DESC",
    SearchOrder.OLDEST: "c.author_seconds, f.id",
    SearchOrder.NEWEST: "c.author_seconds DESC, f.id DESC",
}


def _folder(text: str) -> str:
    folder = text.strip("/") if isinstance(text, str) else ""
    if not folder or folder == MARKER:
        raise SearchRequestError("a folder needs a name")
    return folder


def _sha(text: str) -> str:
    if not isinstance(text, str) or _OBJECT_ID.fullmatch(text) is None:
        raise SearchRequestError("commits are named by their full ID")
    return text


def _text(value: Any) -> str | None:
    if type(value) is not str:
        raise RestoreError
    return None if value == MARKER else value


Clause = tuple[str, list[Any]]


def _joined(clauses: Iterable[Clause]) -> Clause:
    parts = list(clauses)
    if not parts:
        return "1", []
    return " AND ".join(text for text, _ in parts), [
        value for _, values in parts for value in values
    ]


class _Filter:
    __slots__ = ("area", "checks", "kept", "times")

    def __init__(self, checks: list[Clause], times: list[Clause], kept: Clause, area: str | None):
        self.checks = checks
        self.times = times
        self.kept = kept
        self.area = area

    def in_area(self) -> Clause:
        if self.area is None:
            return "1", []
        return f"(ch.old_path IN {_LISTED} OR ch.new_path IN {_LISTED})", [self.area, self.area]

    def touches(self, *, kept_only: bool = True) -> Clause:
        assert self.area is not None
        kept, values = self.kept if kept_only else ("", [])
        return (
            "c.id IN (SELECT ch.commit_id FROM changes ch WHERE ch.old_path IN "  # noqa: S608
            f"{_LISTED}{kept} UNION SELECT ch.commit_id FROM changes ch "
            f"WHERE ch.new_path IN {_LISTED}{kept})",
            [self.area, *values, self.area, *values],
        )

    def where(self) -> Clause:
        area = [] if self.area is None else [self.touches()]
        return _joined([*self.checks, *self.times, *area])


class ReadView:
    __slots__ = ("_connection", "_keys", "_records", "_rows", "_state")

    def __init__(self, connection: sqlite3.Connection, state: ViewState, records: Records) -> None:
        self._connection: sqlite3.Connection | None = connection
        self._records = records
        self._state = state
        self._keys: dict[int, PathKey] | None = None
        self._rows: dict[PathKey, list[int]] = {}

    @property
    def closed(self) -> bool:
        return self._connection is None

    def close(self) -> None:
        self._connection = None

    def _reading(self) -> sqlite3.Connection:
        connection = self._connection
        if connection is None or not connection.in_transaction:
            raise ViewClosedError
        return connection

    def state(self) -> ViewState:
        self._reading()
        return self._state

    def _path_keys(self) -> dict[int, PathKey]:
        connection = self._reading()
        if self._keys is None:
            keys: dict[int, PathKey] = {}
            rows: dict[PathKey, list[int]] = {}
            for row, text, fingerprint in connection.execute(
                "SELECT id, text, fingerprint FROM paths"
            ):
                if type(fingerprint) is not str:
                    raise RestoreError
                shown = _text(text)
                if shown is None and not fingerprint:
                    raise RestoreError
                key = PathKey(shown, fingerprint or None)
                keys[row] = key
                rows.setdefault(key, []).append(row)
            self._keys = keys
            self._rows = rows
        return self._keys

    def _key(self, row: int | None) -> PathKey | None:
        if row is None:
            return None
        found = self._path_keys().get(row)
        if found is None:
            raise RestoreError
        return found

    def _path_rows(self, paths: Iterable[PathKey], folders: Iterable[str] = ()) -> list[int]:
        keys = self._path_keys()
        found: set[int] = set()
        for path in paths:
            if not isinstance(path, PathKey):
                raise SearchRequestError("paths are named by their path key")
            found.update(self._rows.get(path, ()))
        prefixes = tuple(_folder(folder) + "/" for folder in folders)
        if prefixes:
            found.update(
                row
                for row, key in keys.items()
                if key.text is not None and key.text.startswith(prefixes)
            )
        return sorted(found)

    def _filter(self, selection: Selection) -> _Filter:
        if not isinstance(selection, Selection):
            raise SearchRequestError("a selection is needed")
        checks: list[Clause] = [
            (
                f"c.visibility IN {_LISTED}",
                [dump(sorted(item.value for item in selection.visibility))],
            )
        ]
        if not selection.merges:
            checks.append((f"NOT {_MERGE}", []))
        if selection.leave_out_commits:
            checks.append(
                (
                    f"c.sha NOT IN {_SHAS}",
                    [dump(sorted(map(_sha, selection.leave_out_commits)))],
                )
            )
        if selection.leave_out_authors:
            checks.append(
                (f"c.author_mapped NOT IN {_LISTED}", [dump(sorted(selection.leave_out_authors))])
            )
        times: list[Clause] = []
        if selection.since is not None:
            times.append(("c.author_seconds >= ?", [to_seconds(selection.since)]))
        if selection.until is not None:
            times.append(("c.author_seconds <= ?", [to_seconds(selection.until)]))
        kept: Clause = ("", [])
        if selection.leave_out_paths:
            kept = (
                f" AND coalesce(ch.new_path, ch.old_path) NOT IN {_LISTED}",
                [dump(self._path_rows(selection.leave_out_paths))],
            )
        area = None
        if not selection.whole:
            area = dump(self._path_rows(selection.paths, selection.folders))
        return _Filter(checks, times, kept, area)

    def people(self) -> tuple[Identity, ...]:
        connection = self._reading()
        return tuple(
            Identity(row, _text(name), _text(email))
            for row, name, email in connection.execute(
                "SELECT id, name, email FROM people ORDER BY id"
            )
        )

    def paths(self) -> tuple[PathKey, ...]:
        self._path_keys()
        return tuple(self._rows)

    def newest_author_seconds(
        self, visibility: frozenset[Visibility] = frozenset({Visibility.REACHABLE})
    ) -> int | None:
        connection = self._reading()
        row = connection.execute(
            f"SELECT max(author_seconds) FROM commits WHERE visibility IN {_LISTED}",  # noqa: S608
            (dump(sorted(item.value for item in visibility)),),
        ).fetchone()
        return None if row[0] is None else int(row[0])

    def commit_changes(self, selection: Selection = EVERYTHING) -> Iterator[CommitChanges]:
        connection = self._reading()
        self._path_keys()
        found = self._filter(selection)
        kept, kept_values = found.kept
        where, values = found.where()
        cursor = connection.execute(
            f"SELECT c.id, c.sha, c.author_mapped, c.author_seconds, c.committer_seconds, "  # noqa: S608
            f"{_MERGE}, c.visibility, {_TOTAL}, {_CUT}, {_UNKNOWN}, {_DETECTION}, ch.kind, "
            "ch.old_path, ch.new_path, ch.score, ch.added_lines, ch.deleted_lines, "
            "ch.line_counts_missing FROM commits c LEFT JOIN changes ch "
            f"ON ch.commit_id = c.id{kept} WHERE {where} "
            "ORDER BY c.author_seconds, c.id, ch.position",
            [*kept_values, *values],
        )
        return self._grouped_changes(cursor)

    def _grouped_changes(self, cursor: sqlite3.Cursor) -> Iterator[CommitChanges]:
        head: tuple[Any, ...] | None = None
        changes: list[ChangeRow] = []
        while True:
            self._reading()
            rows = cursor.fetchmany(BATCH)
            if not rows:
                break
            for row in rows:
                if head is None or row[0] != head[0]:
                    if head is not None:
                        yield self._commit(head, changes)
                    head = row
                    changes = []
                if row[11] is not None:
                    changes.append(
                        ChangeRow(
                            member(ChangeKind, row[11]),
                            self._key(row[12]),
                            self._key(row[13]),
                            row[14],
                            row[15],
                            row[16],
                            None if row[17] is None else member(LineCountGap, row[17]),
                        )
                    )
        if head is not None:
            yield self._commit(head, changes)

    def _commit(self, row: tuple[Any, ...], changes: list[ChangeRow]) -> CommitChanges:
        total = row[7]
        if total is not None and type(total) is not int:
            raise RestoreError
        return CommitChanges(
            from_blob(row[1]),
            row[2],
            row[3],
            row[4],
            bool(row[5]),
            member(Visibility, row[6]),
            tuple(changes),
            total,
            bool(row[8]),
            bool(row[9]),
            member(RenameDetection, row[10]),
        )

    def path_lineage(
        self,
        paths: Iterable[PathKey],
        visibility: frozenset[Visibility] = frozenset({Visibility.REACHABLE}),
    ) -> Iterator[LineageRow]:
        connection = self._reading()
        rows = dump(self._path_rows(paths))
        cursor = connection.execute(
            "SELECT c.sha, c.author_seconds, c.visibility, ch.kind, ch.old_path, ch.new_path, "  # noqa: S608
            f"{_DETECTION} FROM changes ch JOIN commits c ON c.id = ch.commit_id "
            f"WHERE ch.kind IN {_LISTED} AND c.visibility IN {_LISTED} AND NOT {_MERGE} "
            f"AND (ch.old_path IN {_LISTED} OR ch.new_path IN {_LISTED}) "
            "ORDER BY c.author_seconds, c.id, ch.position",
            (dump(_LINEAGE), dump(sorted(item.value for item in visibility)), rows, rows),
        )
        return self._lineage(cursor)

    def _lineage(self, cursor: sqlite3.Cursor) -> Iterator[LineageRow]:
        while True:
            self._reading()
            rows = cursor.fetchmany(BATCH)
            if not rows:
                return
            for row in rows:
                yield LineageRow(
                    from_blob(row[0]),
                    row[1],
                    member(Visibility, row[2]),
                    member(ChangeKind, row[3]),
                    self._key(row[4]),
                    self._key(row[5]),
                    member(RenameDetection, row[6]),
                )

    def _sums(self, selection: Selection, *, in_area: bool) -> list[Any]:
        connection = self._reading()
        found = self._filter(selection)
        kept, kept_values = found.kept
        area, area_values = found.in_area() if in_area else ("1", [])
        where, values = found.where()
        return connection.execute(
            "SELECT c.sha, c.author_mapped, c.author_seconds, count(ch.position), "  # noqa: S608
            "coalesce(sum(ch.added_lines), 0), coalesce(sum(ch.deleted_lines), 0), "
            f"count(ch.position) - count(ch.added_lines), {_CUT} FROM commits c "
            f"JOIN changes ch ON ch.commit_id = c.id{kept} AND {area} WHERE {where} "
            "GROUP BY c.id ORDER BY c.author_seconds, c.id",
            [*kept_values, *area_values, *values],
        ).fetchall()

    def commit_sizes(self, selection: Selection = EVERYTHING) -> tuple[CommitSize, ...]:
        return tuple(
            CommitSize(
                from_blob(row[0]), row[1], row[2], row[3], row[4] + row[5], row[6], bool(row[7])
            )
            for row in self._sums(selection, in_area=False)
        )

    def area_commits(self, selection: Selection = EVERYTHING) -> tuple[AreaCommit, ...]:
        return tuple(
            AreaCommit(from_blob(row[0]), row[1], row[2], row[3], row[4], row[5], row[6])
            for row in self._sums(selection, in_area=True)
        )

    def references(self, selection: Selection = EVERYTHING) -> tuple[Reference, ...]:
        connection = self._reading()
        where, values = self._filter(selection).where()
        rows = connection.execute(
            "SELECT c.sha, c.author_seconds, r.kind, r.object_id, r.available, t.visibility, "  # noqa: S608
            "t.author_seconds FROM commits c JOIN commit_references r ON r.commit_id = c.id "
            f"LEFT JOIN commits t ON t.sha = r.object_id WHERE {where} "
            "ORDER BY c.author_seconds, c.id, r.position",
            values,
        )
        return tuple(
            Reference(
                from_blob(row[0]),
                row[1],
                member(CommitReferenceKind, row[2]),
                from_blob(row[3]),
                None if row[4] is None else bool(row[4]),
                None if row[5] is None else member(Visibility, row[5]),
                row[6],
            )
            for row in rows
        )

    def tags(self) -> tuple[TagRow, ...]:
        connection = self._reading()
        found: list[TagRow] = []
        for (saved,) in connection.execute("SELECT saved FROM refs ORDER BY position"):
            ref = restore(RedactedRef, parse(saved))
            if ref.kind is not RefKind.TAG:
                continue
            commit = ref.peeled_commit
            if commit is None and ref.target_type is ObjectType.COMMIT:
                commit = ref.target
            row = None
            if commit is not None:
                row = connection.execute(
                    "SELECT visibility, committer_seconds FROM commits WHERE sha = ?",
                    (bytes.fromhex(commit),),
                ).fetchone()
            found.append(
                TagRow(
                    None if ref.name.hidden else ref.name.text,
                    ref.name.fingerprint,
                    commit,
                    None if row is None else member(Visibility, row[0]),
                    None if row is None else row[1],
                )
            )
        return tuple(found)

    def counted(self, selection: Selection = EVERYTHING) -> Counted:
        connection = self._reading()
        found = self._filter(selection)
        kept, kept_values = found.kept
        reasons: list[Clause] = [
            (f"WHEN NOT ({text}) THEN '{reason}' ", values)
            for (text, values), reason in zip(found.checks, self._reasons(selection), strict=True)
        ]
        cases, case_values = (
            "".join(text for text, _ in reasons),
            [value for _, values in reasons for value in values],
        )
        scope = list(found.times)
        if found.area is not None:
            touches, touch_values = found.touches(kept_only=False)
            scope.append((f"({touches} OR {_UNKNOWN})", touch_values))
        where, values = _joined(scope)
        changed = f"EXISTS (SELECT 1 FROM changes ch WHERE ch.commit_id = c.id{kept})"  # noqa: S608
        missing = (
            "EXISTS (SELECT 1 FROM changes ch WHERE ch.commit_id = c.id "  # noqa: S608
            f"AND ch.line_counts_missing IS NOT NULL{kept})"
        )
        rows = connection.execute(
            f"SELECT CASE {cases}WHEN {_UNKNOWN} THEN 'unknown' "  # noqa: S608
            f"WHEN NOT {changed} THEN 'no_changes' ELSE '' END AS reason, count(*), "
            f"total({_CUT}), total({_DETECTION} <> 'full'), total({missing}) "
            f"FROM commits c WHERE {where} GROUP BY reason",
            [*case_values, *kept_values, *kept_values, *values],
        ).fetchall()
        left_out = dict.fromkeys(LeftOut, 0)
        counted = unknown = cut = limited = gaps = 0
        for reason, count, cut_count, limited_count, gap_count in rows:
            if reason == "":
                counted, cut = count, int(cut_count)
                limited, gaps = int(limited_count), int(gap_count)
            elif reason == "unknown":
                unknown = count
            else:
                left_out[member(LeftOut, reason)] = count
        return Counted(counted, MappingProxyType(left_out), unknown, cut, limited, gaps)

    @staticmethod
    def _reasons(selection: Selection) -> list[LeftOut]:
        found = [LeftOut.VISIBILITY]
        if not selection.merges:
            found.append(LeftOut.MERGE)
        if selection.leave_out_commits:
            found.append(LeftOut.COMMIT)
        if selection.leave_out_authors:
            found.append(LeftOut.AUTHOR)
        return found

    @staticmethod
    def _bounds(
        visibility: frozenset[Visibility], since: datetime | None, until: datetime | None
    ) -> Clause:
        clauses: list[Clause] = [
            (f"c.visibility IN {_LISTED}", [dump(sorted(item.value for item in visibility))])
        ]
        if since is not None:
            clauses.append(("c.author_seconds >= ?", [to_seconds(since)]))
        if until is not None:
            clauses.append(("c.author_seconds <= ?", [to_seconds(until)]))
        return _joined(clauses)

    def matching_messages(
        self,
        search: Search,
        *,
        visibility: frozenset[Visibility] = REACHABLE,
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = SEARCH_LIMIT,
    ) -> Ranked[CommitMatch]:
        connection = self._reading()
        where, values = self._bounds(visibility, since, until)
        rows = connection.execute(
            "SELECT c.sha, c.visibility FROM message_search s "  # noqa: S608
            f"JOIN commits c ON c.id = s.rowid WHERE message_search MATCH ? AND {where} "
            "ORDER BY bm25(message_search), c.author_seconds DESC, c.id DESC LIMIT ?",
            (ranked_expression(search), *values, check_limit(limit) + 1),
        ).fetchall()
        return Ranked(
            tuple(
                CommitMatch(from_blob(row[0]), member(Visibility, row[1])) for row in rows[:limit]
            ),
            len(rows) > limit,
        )

    def matching_code(
        self,
        search: Search,
        side: CodeSide = CodeSide.BOTH,
        *,
        visibility: frozenset[Visibility] = REACHABLE,
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = SEARCH_LIMIT,
        order: SearchOrder = SearchOrder.RELEVANCE,
    ) -> Ranked[FileMatch]:
        connection = self._reading()
        expression = ranked_expression(search)
        if side is not CodeSide.BOTH:
            expression = f"{{{CodeSide(side).value}}} : ({expression})"
        where, values = self._bounds(visibility, since, until)
        rows = connection.execute(
            "SELECT c.sha, c.visibility, f.old_path, f.new_path FROM code_search s "  # noqa: S608
            "JOIN code_files f ON f.id = s.rowid JOIN commits c ON c.id = f.commit_id "
            f"WHERE code_search MATCH ? AND {where} ORDER BY {_ORDERS[order]} LIMIT ?",
            (expression, *values, check_limit(limit) + 1),
        ).fetchall()
        return Ranked(
            tuple(
                FileMatch(
                    from_blob(row[0]),
                    member(Visibility, row[1]),
                    self._key(row[2]),
                    self._key(row[3]),
                )
                for row in rows[:limit]
            ),
            len(rows) > limit,
        )

    def matching_paths(self, search: Search, *, limit: int = SEARCH_LIMIT) -> Ranked[PathKey]:
        connection = self._reading()
        rows = connection.execute(
            "SELECT rowid FROM path_search WHERE path_search MATCH ? "
            "ORDER BY bm25(path_search), rowid LIMIT ?",
            (ranked_expression(search), check_limit(limit) + 1),
        ).fetchall()
        keys = (self._key(row[0]) for row in rows[:limit])
        return Ranked(
            tuple(dict.fromkeys(key for key in keys if key is not None)), len(rows) > limit
        )

    def load_commits(self, commits: Iterable[str]) -> tuple[StoredCommit, ...]:
        self._reading()
        asked = [_sha(commit) for commit in dict.fromkeys(commits)]
        ids = self._records.ids(asked)
        return tuple(self._records.load(ids[commit] for commit in asked if commit in ids))

    def commits_starting(self, prefix: str, *, limit: int = SEARCH_LIMIT) -> Ranked[CommitMatch]:
        connection = self._reading()
        if not isinstance(prefix, str) or _SHORT_ID.fullmatch(prefix) is None:
            raise SearchRequestError("a shortened commit ID needs 7 to 64 hexadecimal digits")
        lowest = bytes.fromhex(prefix + "0" * (len(prefix) % 2))
        highest = bytes.fromhex(prefix.ljust(64, "f"))
        rows = connection.execute(
            "SELECT sha, visibility FROM commits WHERE sha >= ? AND sha <= ? ORDER BY sha LIMIT ?",
            (lowest, highest, check_limit(limit) + 1),
        ).fetchall()
        return Ranked(
            tuple(
                CommitMatch(from_blob(row[0]), member(Visibility, row[1])) for row in rows[:limit]
            ),
            len(rows) > limit,
        )
