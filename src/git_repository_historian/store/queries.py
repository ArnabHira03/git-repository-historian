from __future__ import annotations

import re
import sqlite3
import unicodedata
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from datetime import UTC, datetime
from types import MappingProxyType, TracebackType
from typing import Any, Final, TypeVar

from git_repository_historian.redaction.errors import RestoreError
from git_repository_historian.redaction.models import (
    IdentifierType,
    RedactedCertainty,
    RedactedHeadState,
    RedactedRef,
    RedactedWarning,
    SafeName,
)
from git_repository_historian.redaction.restore import restore
from git_repository_historian.store.aggregates import ReadView
from git_repository_historian.store.database import (
    guarded,
    open_database,
    read_meta,
    read_revision,
    transaction,
)
from git_repository_historian.store.errors import (
    IndexDamagedError,
    SearchRequestError,
    ViewOpenError,
)
from git_repository_historian.store.location import Current, IndexFolder
from git_repository_historian.store.models import (
    CodeMatch,
    CodeSide,
    CodeStatus,
    CommitMatch,
    CommitsFound,
    Coverage,
    Cursor,
    IndexState,
    Note,
    Outdated,
    Page,
    PathMatch,
    RefsFound,
    Relatives,
    Stamp,
    StoredCommit,
    ViewState,
    Visibility,
)
from git_repository_historian.store.records import (
    Records,
    change_kind,
    dump,
    from_blob,
    member,
    parse,
    to_blob,
)

DEFAULT_LIMIT: Final = 100
MAXIMUM_LIMIT: Final = 10_000
MAXIMUM_SEARCH: Final = 10_000
_OBJECT_ID: Final = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_LATEST: Final = Cursor((1 << 63) - 1, (1 << 63) - 1, 0)

T = TypeVar("T")


def _is_searchable(character: str) -> bool:
    category = unicodedata.category(character)
    return category[0] in "LN" or category == "Co"


def search_expression(text: str, *, phrase: bool, prefix: bool) -> str:
    if not isinstance(text, str) or len(text) > MAXIMUM_SEARCH:
        raise SearchRequestError(f"search text must be at most {MAXIMUM_SEARCH} characters")
    usable = text.replace("\0", " ").encode("utf-8", "replace").decode("utf-8")
    words = [usable] if phrase else usable.split()
    words = [word for word in words if any(map(_is_searchable, word))]
    if not words:
        raise SearchRequestError("search text needs at least one letter or digit")
    quoted = ['"' + word.replace('"', '""') + '"' for word in words]
    if prefix:
        quoted = [word + " *" for word in quoted]
    return " ".join(quoted)


def _seconds(when: datetime) -> int:
    if when.utcoffset() is None:
        raise SearchRequestError("dates need a time zone")
    return int(when.timestamp())


def _check_limit(limit: int) -> int:
    if type(limit) is not int or not 0 < limit <= MAXIMUM_LIMIT:
        raise SearchRequestError(f"the limit must be between 1 and {MAXIMUM_LIMIT}")
    return limit


def read_state(connection: sqlite3.Connection, outdated: Outdated | None = None) -> IndexState:
    meta = read_meta(connection)
    row = connection.execute("SELECT certainty, warnings, taken FROM snapshot").fetchone()
    if row is None:
        raise RestoreError
    warnings = parse(row[1])
    if type(warnings) is not list:
        raise RestoreError
    code = dict.fromkeys(CodeStatus, 0)
    commits = gone = 0
    for status, visibility, count in connection.execute(
        "SELECT code_status, visibility, count(*) FROM commits GROUP BY code_status, visibility"
    ):
        code[member(CodeStatus, status)] += count
        commits += count
        gone += count if member(Visibility, visibility) is Visibility.GONE else 0
    return IndexState(
        snapshot_time=_time(row[2]),
        checked_time=_time(int(meta["checked"])),
        history=restore(RedactedCertainty, parse(row[0])),
        warnings=tuple([restore(RedactedWarning, warning) for warning in warnings]),
        coverage=Coverage(commits, gone, MappingProxyType(code)),
        outdated=outdated,
        last_update_failed=meta.get("failed", "") != "",
    )


def _time(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


class HistoryIndex:
    def __init__(
        self,
        folder: IndexFolder,
        lease: AbstractContextManager[Current | None],
        current: Current,
        *,
        outdated: Outdated | None = None,
        notes: tuple[Note, ...] = (),
    ) -> None:
        self._folder = folder
        self._lease = lease
        self._current = current
        self._outdated = outdated
        self._viewing = False
        self.notes = notes
        path = folder.file(current.name)
        folder.check_file(path)
        self._connection = open_database(path, writable=False)
        try:
            with guarded():
                self.policy_version = read_meta(self._connection).get("policy", "")
        except BaseException:
            self._connection.close()
            raise
        self._records = Records(self._connection, self.policy_version)

    def __enter__(self) -> HistoryIndex:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._connection.close()
        self._lease.__exit__(None, None, None)

    @contextmanager
    def _reading(self) -> Iterator[sqlite3.Connection]:
        if self._viewing:
            raise ViewOpenError
        try:
            with guarded(), transaction(self._connection, writing=False):
                yield self._connection
        except IndexDamagedError:
            self._folder.mark_damaged(self._current.name)
            raise

    @contextmanager
    def read_view(self) -> Iterator[ReadView]:
        with self._reading() as connection:
            self._viewing = True
            try:
                stamp = Stamp(self._current.name, read_revision(connection))
                view = ReadView(connection, ViewState(self._state(), stamp))
                try:
                    yield view
                finally:
                    view.close()
            finally:
                self._viewing = False

    @property
    def repository_id(self) -> str:
        return self._current.repository_id

    def _state(self) -> IndexState:
        return read_state(self._connection, self._outdated)

    def state(self) -> IndexState:
        with self._reading():
            return self._state()

    def commits(self, commits: Sequence[str]) -> CommitsFound:
        for sha in commits:
            if not isinstance(sha, str) or _OBJECT_ID.fullmatch(sha) is None:
                raise SearchRequestError("commits are looked up by their full ID")
        with self._reading():
            ids = self._records.ids(commits)
            return CommitsFound(
                tuple(self._records.load(ids[sha] for sha in commits if sha in ids)),
                tuple(sha for sha in commits if sha not in ids),
                self._state(),
            )

    def find_commits(
        self,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
        person: str | None = None,
        path: str | SafeName | None = None,
        include_gone: bool = True,
        limit: int = DEFAULT_LIMIT,
        after: Cursor | None = None,
    ) -> Page[StoredCommit]:
        where: list[str] = []
        values: list[Any] = []
        if since is not None:
            where.append("c.committer_seconds >= ?")
            values.append(_seconds(since))
        if until is not None:
            where.append("c.committer_seconds <= ?")
            values.append(_seconds(until))
        with self._reading():
            if person is not None:
                people = self._people(person)
                names = ("author", "author_mapped", "committer", "committer_mapped")
                listed = "(SELECT value FROM json_each(?))"
                where.append("(" + " OR ".join(f"c.{name} IN {listed}" for name in names) + ")")
                values += [people] * len(names)
            if path is not None:
                paths = self._paths(path)
                where.append(
                    "c.id IN (SELECT commit_id FROM changes WHERE old_path IN "
                    "(SELECT value FROM json_each(?)) UNION SELECT commit_id FROM changes "
                    "WHERE new_path IN (SELECT value FROM json_each(?)))"
                )
                values += [paths, paths]
            return self._page(
                "SELECT c.committer_seconds, c.id, 0 FROM commits c WHERE ",
                where,
                values,
                lambda row: self._records.load([row[1]])[0],
                include_gone=include_gone,
                limit=limit,
                after=after,
                row="c.id",
            )

    def _people(self, text: str) -> str:
        wanted = text.casefold()
        if not wanted:
            raise SearchRequestError("a person's name or email cannot be empty")
        return dump(
            [
                row
                for row, name, email in self._connection.execute(
                    "SELECT id, name, email FROM people"
                )
                if wanted in name.casefold() or wanted in email.casefold()
            ]
        )

    def _paths(self, path: str | SafeName) -> str:
        if isinstance(path, SafeName):
            if path.identifier is not IdentifierType.PATH:
                raise SearchRequestError("the name does not belong to a path")
            if path.fingerprint is not None:
                rows = self._connection.execute(
                    "SELECT id FROM paths WHERE fingerprint = ? AND fingerprint <> ''",
                    (path.fingerprint,),
                )
                return dump([row for (row,) in rows])
            path = path.text
        text = path.rstrip("/")
        if not text:
            raise SearchRequestError("a path cannot be empty")
        rows = self._connection.execute(
            "SELECT id FROM paths WHERE text = ? OR (text > ? AND text < ?)",
            (text, f"{text}/", f"{text}0"),
        )
        return dump([row for (row,) in rows])

    def search_messages(
        self,
        text: str,
        *,
        phrase: bool = False,
        prefix: bool = False,
        include_gone: bool = True,
        limit: int = DEFAULT_LIMIT,
        after: Cursor | None = None,
    ) -> Page[CommitMatch]:
        expression = search_expression(text, phrase=phrase, prefix=prefix)
        with self._reading():
            return self._page(
                "SELECT c.committer_seconds, c.id, 0, c.sha, c.visibility "
                "FROM message_search s JOIN commits c ON c.id = s.rowid "
                "WHERE message_search MATCH ? AND ",
                [],
                [expression],
                lambda row: CommitMatch(from_blob(row[3]), member(Visibility, row[4])),
                include_gone=include_gone,
                limit=limit,
                after=after,
                row="c.id",
            )

    def search_paths(
        self,
        text: str,
        *,
        phrase: bool = False,
        prefix: bool = False,
        include_gone: bool = True,
        limit: int = DEFAULT_LIMIT,
        after: Cursor | None = None,
    ) -> Page[PathMatch]:
        expression = search_expression(text, phrase=phrase, prefix=prefix)
        with self._reading():
            found = dump(
                [
                    row
                    for (row,) in self._connection.execute(
                        "SELECT rowid FROM path_search WHERE path_search MATCH ?", (expression,)
                    )
                ]
            )
            return self._page(
                "SELECT c.committer_seconds, c.id, h.position, c.sha, c.visibility, h.kind, "
                "h.old_path, h.new_path FROM changes h JOIN commits c ON c.id = h.commit_id "
                "WHERE (h.commit_id, h.position) IN ("
                "SELECT commit_id, position FROM changes WHERE old_path IN "
                "(SELECT value FROM json_each(?)) UNION SELECT commit_id, position FROM changes "
                "WHERE new_path IN (SELECT value FROM json_each(?))) AND ",
                [],
                [found, found],
                lambda row: PathMatch(
                    from_blob(row[3]),
                    member(Visibility, row[4]),
                    change_kind(row[5]),
                    self._records.path(row[6]),
                    self._records.path(row[7]),
                ),
                include_gone=include_gone,
                limit=limit,
                after=after,
                row="c.id",
                position="h.position",
            )

    def search_code(
        self,
        text: str,
        *,
        side: CodeSide = CodeSide.BOTH,
        phrase: bool = False,
        prefix: bool = False,
        include_gone: bool = True,
        limit: int = DEFAULT_LIMIT,
        after: Cursor | None = None,
    ) -> Page[CodeMatch]:
        expression = search_expression(text, phrase=phrase, prefix=prefix)
        chosen = CodeSide(side)
        if chosen is not CodeSide.BOTH:
            expression = f"{{{chosen.value}}} : ({expression})"
        with self._reading():
            return self._page(
                "SELECT c.committer_seconds, f.id, 0, c.sha, c.visibility, f.old_path, "
                "f.new_path FROM code_search s JOIN code_files f ON f.id = s.rowid "
                "JOIN commits c ON c.id = f.commit_id WHERE code_search MATCH ? AND ",
                [],
                [expression],
                lambda row: CodeMatch(
                    from_blob(row[3]),
                    member(Visibility, row[4]),
                    self._records.path(row[5]),
                    self._records.path(row[6]),
                ),
                include_gone=include_gone,
                limit=limit,
                after=after,
                row="f.id",
            )

    def _page(
        self,
        select: str,
        where: list[str],
        values: list[Any],
        build: Callable[[Any], T],
        *,
        include_gone: bool,
        limit: int,
        after: Cursor | None,
        row: str,
        position: str = "0",
    ) -> Page[T]:
        wanted = _check_limit(limit)
        start = after or _LATEST
        conditions = list(where)
        if not include_gone:
            conditions.append(f"c.visibility <> '{Visibility.GONE.value}'")
        conditions.append(f"(c.committer_seconds, {row}, -{position}) < (?, ?, ?)")
        rows = self._connection.execute(
            f"{select}{' AND '.join(conditions)} "
            f"ORDER BY c.committer_seconds DESC, {row} DESC, 3 LIMIT ?",
            (*values, start.seconds, start.row, -start.position, wanted + 1),
        ).fetchall()
        shown = rows[:wanted]
        following = Cursor(*shown[-1][:3]) if len(rows) > wanted else None
        return Page(tuple([build(found) for found in shown]), following, self._state())

    def refs(self) -> RefsFound:
        with self._reading():
            head: RedactedHeadState = self._records.snapshot().head
            refs = tuple(
                [
                    restore(RedactedRef, parse(saved))
                    for (saved,) in self._connection.execute(
                        "SELECT saved FROM refs ORDER BY position"
                    )
                ]
            )
            return RefsFound(head, refs, self._state())

    def relatives(self, commit: str) -> Relatives:
        if not isinstance(commit, str) or _OBJECT_ID.fullmatch(commit) is None:
            raise SearchRequestError("commits are looked up by their full ID")
        with self._reading():
            row = self._records.ids([commit]).get(commit)
            children = tuple(
                [
                    from_blob(sha)
                    for (sha,) in self._connection.execute(
                        "SELECT DISTINCT c.sha FROM parents p JOIN commits c ON c.id = p.commit_id "
                        "WHERE p.parent = ? ORDER BY c.committer_seconds DESC, c.id DESC",
                        (to_blob(commit),),
                    )
                ]
            )
            parents = () if row is None else tuple(self._records.parents(row))
            return Relatives(commit, row is not None, parents, children, self._state())
